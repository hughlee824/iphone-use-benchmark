"""Verify the archived iphone-use observation at an isolated task boundary."""
from hashlib import sha256
import json
from pathlib import Path
import re
import shlex

if __package__:
    from . import capture, diagnostics
else:  # benchmark/simple.py
    import capture
    import diagnostics


_VAR_ROOT = Path('/var').resolve()


def evidence_path(path):
    # Foundation standardizes /private/var to /var on macOS. Never resolve
    # arbitrary symlinks below the system alias or normalize away '..'.
    path = Path(path)
    if _VAR_ROOT == Path('/private/var') and path.parts[:2] == ('/', 'var'):
        return _VAR_ROOT / path.relative_to('/var')
    return path


def _artifact(directory, record, path, name):
    source = evidence_path(record['workspace']) / 'evidence'
    archive = (directory / 'evidence').resolve()
    relative = evidence_path(path).relative_to(source)
    file = archive / relative
    if (relative.name != name or '..' in relative.parts or file.resolve() != file):
        raise ValueError('Unbound artifact')
    digest, = (entry['sha256'] for entry in record['evidence'] if entry['path'] == str(relative))
    data = file.read_bytes()
    if sha256(data).hexdigest() != digest:
        raise ValueError('Artifact changed')
    return data


def app_key(name):
    """Apple can wrap a display name with a direction mark. Keep internal characters intact."""
    # A bundle-ID hit in the query can have a null display name.
    return name.strip('\u200e\u200f\u061c').casefold() if isinstance(name, str) else ''


def app_targets(targets):
    """Past batches sometimes used the exact device label as a key."""
    if not isinstance(targets, dict):
        raise ValueError('ambiguous_app')
    normalized = {app_key(label): bundle for label, bundle in targets.items()}
    if '' in normalized or len(normalized) != len(targets):
        raise ValueError('ambiguous_app')
    return normalized


def app_bundle(page, label):
    key = app_key(label)
    total = page.get('total', len(page['apps']))  # Older receipts omitted total.
    matches = [a['bundleId'] for a in page['apps'] if app_key(a['name']) == key]
    if (not key or page['offset'] != 0 or page['nextOffset'] is not None
            or type(total) is not int or total != len(page['apps'])
            or len(matches) != 1 or not isinstance(matches[0], str) or not matches[0]):
        raise ValueError('ambiguous_app')
    return matches[0]


def _request_key(reply):
    # --agent-output omits parts of the full receipt. Only compare request
    # identities and outcomes, never rendered AX text or presentation fields.
    action = reply.get('action', reply)
    result = reply.get('result') or {}
    observation = reply.get('observation', reply)
    for part in (observation, action):
        if part.get('session', reply.get('session')) != reply.get('session'):
            raise ValueError('Cross-session receipt')
    observed = observation.get('result') or {}
    cleanup = diagnostics._obj(result.get('cleanup'))
    # Keep missing or malformed flags distinct from either boolean (0 == False, 1 == True).
    flags = (cleanup.get('shutdownAcknowledged'), cleanup.get('connectionsClosed'), cleanup.get('releaseUncertain'))
    release = tuple(flag if type(flag) is bool else None for flag in flags)
    return (reply.get('session'), observed.get('observation'), action.get('id'),
            observation.get('id'), action.get('outcome'), 'action' in reply, reply.get('ok'),
            reply.get('reused'), reply.get('hostPid'), result.get('sessionGeneration'),
            result.get('reason'), diagnostics._obj(result.get('backend')).get('sessionGeneration'), release)


def _extra_control(reply, observed):
    if not isinstance(reply, dict) or not reply.get('session'):
        return False
    result = reply.get('result') or {}
    if ('action' in reply or 'outcome' in reply or 'reused' in reply or 'lifecycle' in reply
            or 'cleanup' in result or 'observation' in reply):
        return True
    # A cached inspect may also archive a screenshot and an observation ID.
    ref = result.get('observation')
    return bool(ref and (reply['session'], ref) not in observed)


_CONTROL = {tool.replace('_', '-') for tool in diagnostics.CORE} | {
    'connect', 'disconnect', 'relaunch', 'terminate'}


def _direct_control(command, cli, *, wrapped=False):
    """Recognize direct CLI calls even if stdout was redirected. Never evaluate shell text."""
    def invokes(words):
        while words and (words[0] in ('env', '/usr/bin/env', 'command', 'exec')
                         or re.match(r'^[A-Za-z_]\w*=', words[0])):
            words = words[1:]
        if len(words) < 2:
            return False
        program = Path(words[0]).name
        if (not wrapped and program in ('sh', 'bash', 'zsh') and len(words) >= 3
                and re.fullmatch(r'-[il]*c', words[1])):
            return _direct_control(words[2], cli, wrapped=True)
        if (words[0] != cli and program != 'iphone-use'
                and words[0] not in ('$IPHONE_USE_CLI', '${IPHONE_USE_CLI}')):
            return False
        args = words[1:]
        while args and args[0].partition('=')[0] in ('--session', '--evidence-dir'):
            args = args[1 if '=' in args[0] else 2:]
        return bool(args and args[0] in _CONTROL and not {'-h', '--help'}.intersection(args))

    parser = shlex.shlex(command.replace('\\\n', ''), posix=True, punctuation_chars='|&;<>\n')
    parser.whitespace, parser.whitespace_split = ' \t\r', True
    words = []
    try:
        for token in parser:
            if token.startswith('<<'):  # Leave heredoc data to the receipt check.
                return invokes(words)
            if re.fullmatch(r'[|&;\n]+', token):
                if invokes(words):
                    return True
                words = []
            else:
                words.append(token)
    except ValueError:
        # Unsupported shell syntax is not evidence of a phone action.
        return False
    return invokes(words)


def check_scored_transport(directory, record):
    """Account for phone operations outside the timed MCP stream, including failed inputs."""
    try:
        source = evidence_path(record['workspace']) / 'evidence'
        seen, observed, expected = set(), set(), {}
        cli = None
        for event, _ in capture._events(directory):
            if event['type'] != 'item.completed':
                continue
            item = event['item']
            if item['type'] == 'mcp_tool_call' and item.get('server') == 'iphone-use':
                if diagnostics.approval_rejected(item):
                    continue
                if item['tool'] == 'connect':
                    cli = item['arguments'].get('cli_path')
                reply = diagnostics._receipt(item['result'])
                key = _request_key(reply)
                seen.add(key)
                if key[1]:
                    observed.add(key[:2])
                files = reply.get('artifacts') or {}
                if 'receipt' in files:
                    path = evidence_path(files['receipt'])
                    if path in expected or path.name != 'receipt.json':
                        raise ValueError('Duplicate or invalid MCP receipt')
                    expected[path] = key
            elif item['type'] == 'command_execution':
                if _direct_control(item.get('command') or '', cli):
                    raise ValueError('Unmetered CLI command')
                # Native CLI outputs one JSON object per line. Permit reading a
                # previously returned receipt, as well as local preflight / apps.
                for line in (item.get('aggregated_output') or '').splitlines():
                    match = re.match(r'^(?:obs|observation)=(o[1-9][0-9]*)\b', line)
                    if match and not any(ref == match[1] for _, ref in observed):
                        raise ValueError('Unmetered CLI observation')
                    if not line.lstrip().startswith('{'):
                        continue
                    try:
                        reply = json.loads(line)
                    except ValueError:
                        continue
                    if _extra_control(reply, observed) and _request_key(reply) not in seen:
                        raise ValueError('Unmetered CLI response')

        # Redirection or truncated stdout can hide the direct CLI response.
        for entry in record['evidence']:
            relative = Path(entry['path'])
            if relative.name != 'receipt.json':
                continue
            path = source / relative
            raw = json.loads(_artifact(directory, record, path, 'receipt.json'))
            if path in expected:
                if _request_key(raw) != expected.pop(path):
                    raise ValueError('Mismatched MCP receipt')
            elif _extra_control(raw, observed):
                raise ValueError('Unmetered archived response')
        if expected:
            raise ValueError('Missing archived MCP receipt')
    except (OSError, KeyError, ValueError, TypeError, AttributeError, OverflowError, RuntimeError) as exc:
        raise ValueError('Incomplete MCP control coverage') from exc


def _environment_connect(directory, record):
    """Match a local CLI's structured output and original receipt before the first MCP call."""
    found = []
    for event, _ in capture._events(directory):
        item = event.get('item') or {}
        if item.get('type') == 'mcp_tool_call' and item.get('server') == 'iphone-use':
            break
        if (event['type'] != 'item.completed' or item.get('type') != 'command_execution'
                or item.get('exit_code') != 0 or item.get('status') != 'completed'):
            continue
        try:
            output = json.loads(item.get('aggregated_output') or '')
        except ValueError:
            continue
        if not isinstance(output, dict) or 'lifecycle' not in output or 'reused' not in output:
            continue
        path = output.pop('artifacts')['receipt']
        output.pop('receipt', None)
        receipt = json.loads(_artifact(directory, record, path, 'receipt.json'))
        if (output != receipt or type(receipt['hostPid']) is not int or receipt['hostPid'] <= 0
                or receipt['mode'] != record['iphone_use_config_before']['saved_mode']):
            raise ValueError('Unverified CLI connection')
        found.append(receipt)
    result, = found
    return result


def _frame(directory, record, receipt, device, generation, home):
    return verify_frame(receipt, device, generation, home,
                        lambda path, name: _artifact(directory, record, path, name))


def verify_frame(receipt, device, generation, home, read):
    """Use the same identity checks before Home and when reviewing the archive."""
    artifacts = receipt['artifacts']
    if Path(artifacts['snapshot']).parent != Path(artifacts['screenshot']).parent:
        raise ValueError('Mismatched observation files')
    snapshot = json.loads(read(artifacts['snapshot'], 'snapshot.json'))
    meta = snapshot['metadata']
    observation = receipt.get('observation', receipt)['result']['observation']
    if (not re.fullmatch(r'o[1-9][0-9]*', observation) or snapshot['observation'] != observation
            or meta['deviceID'] != device or meta['sessionGeneration'] != generation
            or not read(artifacts['screenshot'], 'screenshot.png').startswith(b'\x89PNG\r\n\x1a\n')):
        raise ValueError('Mismatched observation')
    app = meta.get('axApplicationBundleId')
    if home and (meta['axStatus'] != 'available' or meta.get('sourceTruncated') is not False
                 or app != 'com.apple.springboard' or meta['sourceBundleId'] != app or not snapshot['nodes']):
        raise ValueError('Missing complete SpringBoard observation')
    if home and any(n.get('role') in ('alert', 'dialog', 'sheet') for n in snapshot['nodes']):
        raise ValueError('Unexpected overlay on Home')
    return app


def check_home(directory, record, *, first):
    """Return private device/app identities from the owned session for boundary checks."""
    try:
        if 'executor' in record:
            if first:
                raise ValueError('Scored sessions must use MCP')
            if __package__:
                from .managed import check
            else:
                from managed import check
            return check(directory, record)
        session = boundary = None
        closed = False
        apps = []
        cli_pid = None
        for _, _, item in capture.outer_calls(directory, record['session_id']):
            tool = item['tool']
            if closed:
                raise ValueError('Tool call after disconnect')
            if diagnostics.approval_rejected(item):
                if first and boundary is not None and tool not in ('connect', 'disconnect'):
                    continue  # A rejected task action was never dispatched.
                raise ValueError('Approval rejected at isolation boundary')
            reply = diagnostics._receipt(item['result'])
            ok = item['status'] == 'completed' and reply.get('ok') is True
            if session is None:
                if tool == 'connect':
                    connection = reply
                elif not first and tool == 'observe':
                    # Only unscored setup/reset may mix a CLI connection with MCP actions.
                    connection = _environment_connect(directory, record)
                    cli_pid = connection['hostPid']
                else:
                    raise ValueError('Missing connect')
                if (not ok or connection['ok'] is not True or connection['reused'] is not False
                        or connection['lifecycle']['ownership'] != 'created'):
                    raise ValueError('Expected a new control session')
                session, device = connection['session'], connection['device']
                generation = connection['result']['sessionGeneration']
                if (not all(isinstance(x, str) and x.strip() for x in (session, device, generation))
                        or connection['result']['deviceID'] != device):
                    raise ValueError('Incomplete control identity')
                if tool == 'connect':
                    continue
            if tool == 'connect' or item['arguments']['session'] != session or reply['session'] != session:
                raise ValueError('Control session changed')
            if tool == 'disconnect':
                result = reply['result']
                cleanup = result['cleanup']
                if cli_pid is not None and result['hostPid'] != cli_pid:
                    raise ValueError('Different control host')
                closed = (ok and result['session'] == session and result['backend']['deviceID'] == device
                          and result['backend']['sessionGeneration'] == generation
                          and cleanup['shutdownAcknowledged'] is True and cleanup['connectionsClosed'] is True
                          and cleanup['releaseUncertain'] is False)
                if not closed:
                    raise ValueError('Control release not confirmed')
                continue
            if boundary is None and (tool != 'observe' or not ok):
                raise ValueError('Expected an independent initial observation')
            if (reply.get('artifacts') or {}).get('snapshot'):
                app = _frame(directory, record, reply, device, generation, first and boundary is None)
                if app and app != 'com.apple.springboard':
                    apps.append(app)
            elif boundary is None:
                raise ValueError('Missing initial observation')
            if not first or boundary is None:
                boundary = reply if tool == 'observe' and ok else {}
        if not closed or not boundary:
            raise ValueError('Missing Home observation or disconnect')
        if not first:
            _frame(directory, record, boundary, device, generation, True)
        return device, apps
    except (OSError, KeyError, ValueError, TypeError, AttributeError, OverflowError, RuntimeError) as exc:
        raise ValueError('Invalid Home evidence') from exc
