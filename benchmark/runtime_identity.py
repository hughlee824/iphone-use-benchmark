"""Best-effort local code identity for the iphone-use MCP adapter. Never run a sampled file."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys

if __package__:
    from .diagnostics import _receipt
else:
    from diagnostics import _receipt


VERSION = r'(?:development|[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.+-]+)?)'


def _output(*argv):
    return subprocess.check_output(argv, text=True, stderr=subprocess.DEVNULL, timeout=2)


def _descendants(pid):
    children = {}
    for line in _output('/bin/ps', '-axo', 'pid=,ppid=').splitlines():
        child, parent = line.split()
        children.setdefault(parent, []).append(child)
    pending = [str(pid)]
    while pending:
        for child in children.get(pending.pop(), []):
            pending.append(child)
            yield child


def _server_root(pid):
    # The installed adapter launches Python with a relative script and the plugin as cwd.
    command = _output('/bin/ps', '-ww', '-p', pid, '-o', 'command=').strip()
    if not re.fullmatch(r'(?i)(?:.*/)?python[0-9.]* -I -B codex/server\.py', command):
        return None
    if sys.platform == 'darwin':
        lines = _output('/usr/sbin/lsof', '-a', '-p', pid, '-d', 'cwd', '-Fn').splitlines()
        cwd, = [line[1:] for line in lines if line.startswith('n/')]
        return Path(cwd)
    return Path('/proc', pid, 'cwd').resolve(strict=True)


def _plugin_root(pid):
    roots = []
    for child in _descendants(pid):
        try:
            root = _server_root(child)
        except (OSError, subprocess.CalledProcessError):  # A short-lived sibling exited.
            continue
        if root and (root / '.codex-plugin/plugin.json').is_file():
            roots.append(root)
    root, = roots
    return root


def _sha(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _plugin(root):
    manifest = root / '.codex-plugin/plugin.json'
    data = json.loads(manifest.read_bytes())
    if data['name'] != 'iphone-use' or not isinstance(data['version'], str) or not re.fullmatch(VERSION, data['version']):
        raise ValueError('Invalid plugin')
    server = root / 'codex/server.py'
    files = {manifest, server, root / 'codex/mcp.json', root / 'skills/iphone-use/SKILL.md'}
    for directory in (root / 'codex', root / 'skills/iphone-use'):
        files.update(p for p in directory.rglob('*') if p.is_file()
                     and p.suffix in {'.py', '.sh', '.json', '.md', '.yaml', '.yml'})
    parts = {str(p.relative_to(root)): _sha(p) for p in sorted(files)}
    return dict(version=data['version'], server_sha256=parts['codex/server.py'],
                sha256=hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest())


class RuntimeIdentity:
    def __init__(self):
        self.paths = {}
        self.sampled = False
        self.versions = set()
        self.root = self.plugin = self.cli_sha = None

    def observe(self, event, pid):
        item = event.get('item', {})
        if event.get('type') != 'item.completed' or not isinstance(item, dict):
            return
        if item.get('type') == 'command_execution' and item.get('exit_code') == 0:
            output = item.get('aggregated_output')
            command = item.get('command')
            if isinstance(output, str) and isinstance(command, str) and 'preflight.sh' in command:
                self.versions.update(re.findall(
                    rf'^iPhone-use CLI: ({VERSION})\nCLI path: (/[^\n]+)\nXcode: ', output, re.M))
            return
        if (item.get('type') != 'mcp_tool_call'
                or item.get('server') != 'iphone-use' or item.get('status') != 'completed'
                or item.get('error') or not isinstance(item.get('result'), dict)
                or item['result'].get('isError')):
            return
        try:
            receipt = _receipt(item['result'])
            if receipt.get('ok') is not True or receipt.get('isError'):
                return
            path = Path(item['arguments']['cli_path'])
            if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
                raise ValueError('Unknown CLI')
            target = path.resolve(strict=True)
            if self.paths.setdefault(path, target) != target:
                raise ValueError('Changed CLI target')
            if self.cli_sha is None:
                self.cli_sha = _sha(target)
        except (KeyError, OSError, TypeError, ValueError, RuntimeError):
            self.paths[None] = None
        if not self.sampled:
            self.sampled = True
            try:
                self.root = _plugin_root(pid)
                self.plugin = _plugin(self.root)
            except (KeyError, OSError, ValueError, TypeError, RuntimeError, subprocess.SubprocessError):
                pass

    def result(self):
        result = dict(cli_version=None, cli_sha256=None, plugin=None)
        try:
            targets = set(self.paths.values())
            if (self.cli_sha and len(targets) == 1 and None not in targets
                    and all(p.resolve(strict=True) == t for p, t in self.paths.items())
                    and _sha(next(iter(targets))) == self.cli_sha):
                result['cli_sha256'] = self.cli_sha
                versions = {v for v, path in self.versions if Path(path).resolve() in targets}
                if len(versions) == 1:
                    result['cli_version'] = versions.pop()
            if self.plugin and _plugin(self.root) == self.plugin:
                result['plugin'] = self.plugin
        except (OSError, KeyError, TypeError, ValueError, RuntimeError):
            pass
        return result
