"""Device-free tests of the local adapter, including equal labels with different code."""
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmark import runtime_identity as ri


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ('codex/server.py', 'codex/mcp.json', 'skills/iphone-use/SKILL.md',
                     '.codex-plugin/plugin.json'):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text('{"name":"iphone-use","version":"0.4.11"}')
        self.cli = self.root / 'cli'
        self.cli.write_bytes(b'test')
        self.cli.chmod(0o700)
        self.sample = ri.RuntimeIdentity()
        self.event = dict(type='item.completed', item=dict(type='mcp_tool_call', server='iphone-use', status='completed',
                          arguments=dict(cli_path=str(self.cli)), result={'ok': True}))

    def observe(self):
        with patch.object(ri, '_plugin_root', return_value=self.root):
            self.sample.observe(self.event, 100)

    def test_runtime_evidence(self):
        self.sample.observe(dict(type='item.completed', item=dict(type='command_execution', exit_code=0, command='sh scripts/preflight.sh',
            aggregated_output=f'iPhone-use CLI: development\nCLI path: {self.cli}\nXcode: /test\n')), 100)
        self.assertIsNone(self.sample.result()['cli_version'])
        self.observe()
        info = self.sample.result()
        self.assertEqual(info['cli_version'], 'development')
        self.assertEqual(info['cli_sha256'], hashlib.sha256(b'test').hexdigest())
        self.assertEqual(info['plugin']['version'], '0.4.11')
        (self.root / 'codex/server.py').write_text('changed')
        self.assertIsNone(self.sample.result()['plugin'])
        newer = ri._plugin(self.root)
        self.assertEqual(info['plugin']['version'], newer['version'])
        self.assertNotEqual(info['plugin']['sha256'], newer['sha256'])
        self.assertNotEqual(info['plugin']['server_sha256'], newer['server_sha256'])
        (self.root / 'skills/iphone-use/SKILL.md').write_text('updated')
        self.assertNotEqual(ri._plugin(self.root)['sha256'], newer['sha256'])

    def test_failed_calls_do_not_establish_identity(self):
        for changes in ({'status': 'failed'}, {'error': {'message': 'failure'}},
                        {'result': {'ok': True, 'isError': True}}):
            event = dict(self.event, item=dict(self.event['item'], **changes))
            self.sample.observe(event, 100)
            self.assertFalse(any(self.sample.result().values()))

    def test_other_output_is_not_preflight(self):
        output = f'iPhone-use CLI: 0.12.1\nCLI path: {self.cli}\nXcode: /test\n'
        self.sample.observe(dict(type='item.completed', item=dict(type='command_execution',
            exit_code=0, command='cat example.txt', aggregated_output=output)), 100)
        self.observe()
        self.assertIsNone(self.sample.result()['cli_version'])

    def test_permissions_and_drift(self):
        with patch.object(ri, '_plugin_root', side_effect=PermissionError):
            self.sample.observe(self.event, 100)
        self.assertIsNone(self.sample.result()['plugin'])
        self.assertIsNotNone(self.sample.result()['cli_sha256'])
        self.assertIsNone(self.sample.result()['cli_version'])
        self.cli.write_bytes(b'other')
        self.assertIsNone(self.sample.result()['cli_sha256'])

    def test_unconfirmed_call(self):
        self.event['item']['result'] = {'ok': False}
        self.observe()
        self.assertFalse(any(self.sample.result().values()))

    def test_ambiguous_server(self):
        with patch.object(ri, '_descendants', return_value=['31', '32']), \
                patch.object(ri, '_server_root', return_value=self.root):
            with self.assertRaises(ValueError):
                ri._plugin_root(100)
