from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

from unittest.mock import patch

from benchmark import home_evidence
from benchmark.home_evidence import check_home


class HomeEvidenceTests(unittest.TestCase):
    def test_app_name_ignores_only_boundary_direction_marks_and_case(self):
        target = dict(name='\u200eWhatsApp\u200f', bundleId='chat')
        page = dict(offset=0, nextOffset=None, apps=[dict(name=None, bundleId='helper'),
                    dict(name='', bundleId='unnamed'), target])
        self.assertEqual(home_evidence.app_bundle(page, 'whatsapp'), 'chat')
        self.assertEqual(home_evidence.app_bundle(page, '\u061cWHATSAPP'), 'chat')
        for label in ('Whats', 'Whats\u200eApp', 'WhatsApp ', '\u200e', 'helper'):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, 'ambiguous_app'):
                home_evidence.app_bundle(page, label)
        for changes in (dict(offset=1), dict(nextOffset=3), dict(apps=[dict(target, bundleId='')]),
                        dict(apps=[target, dict(name='WhatsApp', bundleId='other')])):
            with self.subTest(changes=changes), self.assertRaisesRegex(ValueError, 'ambiguous_app'):
                home_evidence.app_bundle(dict(page, **changes), 'whatsapp')

    def test_app_bundle_checks_reported_total_and_supports_legacy_pages(self):
        page = dict(offset=0, nextOffset=None, apps=[dict(name='\u200eNotes', bundleId='notes')])
        self.assertEqual(home_evidence.app_bundle(page, 'Notes'), 'notes')
        self.assertEqual(home_evidence.app_bundle(dict(page, total=1), 'Notes'), 'notes')
        for total in (0, 2, None, True, 1.0, '1'):
            with self.subTest(total=total), self.assertRaisesRegex(ValueError, 'ambiguous_app'):
                home_evidence.app_bundle(dict(page, total=total), 'Notes')

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / 'evidence' / 'frame'
        self.folder.mkdir(parents=True)
        self.record = dict(session_id='thread', workspace=str(self.root), evidence=[])
        self.meta = dict(deviceID='phone', sessionGeneration='gen', axStatus='available',
                         sourceTruncated=False, axApplicationBundleId='com.apple.springboard',
                         sourceBundleId='com.apple.springboard')
        self.snapshot = dict(observation='o2', metadata=self.meta, nodes=[{}])
        self.save_frame()
        self.connect = self.item('connect', reused=False, device='phone', lifecycle=dict(ownership='created'),
                                 result=dict(deviceID='phone', sessionGeneration='gen'))
        self.observe = self.item('observe', result=dict(observation='o2'),
                                 artifacts=dict(snapshot=str(self.folder/'snapshot.json'),
                                                screenshot=str(self.folder/'screenshot.png')))
        self.cleanup = dict(shutdownAcknowledged=True, connectionsClosed=True, releaseUncertain=False)
        self.disconnect = self.item('disconnect', result=dict(session='control', cleanup=self.cleanup,
                                    backend=dict(deviceID='phone', sessionGeneration='gen')))

    def save_frame(self):
        self.record['evidence'] = []
        for name, data in [('snapshot.json', json.dumps(self.snapshot).encode()),
                           ('screenshot.png', b'\x89PNG\r\n\x1a\nframe')]:
            (self.folder/name).write_bytes(data)
            self.record['evidence'].append(dict(path='frame/'+name, sha256=sha256(data).hexdigest()))

    def item(self, tool, **reply):
        return dict(type='mcp_tool_call', server='iphone-use', tool=tool, status='completed',
                    arguments=dict(session='control'), result=dict(ok=True, session='control', **reply))

    def check(self, *steps, first=True):
        events = [dict(type='thread.started', thread_id='thread')]
        for i, item in enumerate(steps):
            events.extend(dict(type='item.'+kind, item=dict(item, id=str(i))) for kind in ('started', 'completed'))
        (self.root/'events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
        (self.root/'event-times.jsonl').write_text(''.join(
            json.dumps(dict(line=i, elapsed_s=i))+'\n' for i in range(1, len(events)+1)))
        return check_home(self.root, self.record, first=first)

    def test_foundation_temp_alias_only_matches_the_same_workspace(self):
        self.record['workspace'] = '/private/var/folders/example/this-task'
        files = self.observe['result']['artifacts']
        with patch.object(home_evidence, '_VAR_ROOT', Path('/private/var')):
            for root in ('/var', '/private/var'):
                for key, name in [('snapshot', 'snapshot.json'), ('screenshot', 'screenshot.png')]:
                    files[key] = root + '/folders/example/this-task/evidence/frame/' + name
                self.assertEqual(self.check(self.connect, self.observe, self.disconnect), ('phone', []))
            for other in ('other-task', 'this-task/evidence/../..', 'this-task/../this-task'):
                files['snapshot'] = '/var/folders/example/' + other + '/evidence/frame/snapshot.json'
                with self.assertRaises(ValueError):
                    self.check(self.connect, self.observe, self.disconnect)

    def test_tasks_start_and_environment_finishes_with_independent_observation(self):
        action = self.item('home', action=dict(outcome='unknown'))
        action.update(status='failed')
        action['result']['ok'] = False
        c, o, d = self.connect, self.observe, self.disconnect
        self.assertEqual(self.check(c, o, action, d), ('phone', []))
        self.assertEqual(self.check(c, o, action, o, d, first=False), ('phone', []))
        for steps, first in [((c, action, o, d), True), ((c, action, o, d), False), ((c, o, action, d), False),
                             ((c, o), True), ((c, o, d, o), True), ((c, o, c, o, d), False)]:
            with self.assertRaises(ValueError):
                self.check(*steps, first=first)

    def test_only_environment_may_use_a_bound_cli_connection(self):
        # CLI setup produced no MCP connect. Its stdout must match the archived
        # receipt, and MCP must then observe and release that same connection.
        c, o, d = self.connect, self.observe, self.disconnect
        self.check(c, o, d)
        original = json.loads((self.root/'events.jsonl').read_text().splitlines()[0])
        events = [json.loads(line) for line in (self.root/'events.jsonl').read_text().splitlines()][3:]
        receipt = dict(c['result'], mode='standard', hostPid=17)
        self.record['iphone_use_config_before'] = {'saved_mode': 'standard'}
        path = self.folder/'receipt.json'
        path.write_text(json.dumps(receipt))
        entry = dict(path='frame/receipt.json', sha256=sha256(path.read_bytes()).hexdigest())
        self.record['evidence'].append(entry)

        def run(*, first=False, pid=17, copies=1, late=False, **changes):
            stdout = dict(receipt, artifacts={'receipt':str(path)})
            stdout.update(changes)
            command = dict(type='item.completed', item=dict(type='command_execution', exit_code=0,
                           status='completed', aggregated_output=json.dumps(stdout)))
            events[-1]['item']['result']['result']['hostPid'] = pid
            rows = [original] + (events + [command] if late else [command]*copies + events)
            (self.root/'events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in rows))
            (self.root/'event-times.jsonl').write_text(''.join(
                json.dumps(dict(line=i, elapsed_s=i))+'\n' for i in range(1, len(rows)+1)))
            return check_home(self.root, self.record, first=first)

        self.assertEqual(run(), ('phone', []))
        for changes in (dict(first=True), dict(pid=18), dict(copies=2), dict(late=True),
                        dict(session='other'), dict(artifacts={'receipt':str(self.root/'receipt.json')})):
            with self.subTest(changes=changes), self.assertRaises(ValueError):
                run(**changes)
        self.record['iphone_use_config_before']['saved_mode'] = 'runner'
        with self.assertRaises(ValueError):
            run()
        self.record['iphone_use_config_before']['saved_mode'] = 'standard'
        entry['sha256'] = '0'*64
        with self.assertRaises(ValueError):
            run()

    def archive_receipt(self, folder, reply):
        path = self.root/'evidence'/folder/'receipt.json'
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(reply))
        self.record['evidence'].append(dict(path=folder+'/receipt.json', sha256=sha256(path.read_bytes()).hexdigest()))
        return str(path)

    def shell(self, output, code=0):
        return dict(type='command_execution', status='failed' if code else 'completed',
                    exit_code=code, aggregated_output=output if isinstance(output, str) else json.dumps(output))

    def scored(self, *extra):
        self.check(self.connect, self.observe, *extra, self.disconnect)
        home_evidence.check_scored_transport(self.root, self.record)

    def test_scored_transport_rejects_an_extra_cli_input_even_without_archive(self):
        for output in [dict(session='control', action=dict(outcome='completed')),
                       dict(session='other', outcome='unknown', ok=False),
                       dict(session='control', result=dict(observation='o3')),
                       dict(session='control', result=dict(cleanup={})),
                       dict(session='other', lifecycle=dict(ownership='created')),
                       'obs=o3 ax=available\n', 'note\n{"session":"control","outcome":"completed"}']:
            with self.subTest(output=output), self.assertRaisesRegex(ValueError, 'MCP control coverage'):
                self.scored(self.shell(output, code=1))

    def test_scored_transport_detects_redirected_cli_control_from_archive(self):
        for folder, reply in [('unmatched', dict(session='control', action=dict(outcome='completed'))),
                              ('foreign', dict(session='other', result=dict(observation='o2')))]:
            self.archive_receipt(folder, reply)
            with self.subTest(folder=folder), self.assertRaisesRegex(ValueError, 'MCP control coverage'):
                self.scored(self.shell(''))
            self.record['evidence'].pop()

    def test_scored_transport_detects_unarchived_direct_cli_calls(self):
        self.connect['arguments']['cli_path'] = '/tmp/custom build/phone'
        for cmd in ('iphone-use --session control tap o2 --x 10 --y 20 --observe >out.json',
                    '/bin/zsh -lc \'"$IPHONE_USE_CLI" --session="$id" observe | head\'',
                    'cd /tmp && "/tmp/custom build/phone" --session control type o2 --stdin > result',
                    '/usr/bin/env FOO=1 /usr/local/bin/iphone-use --evidence-dir out --session id text-finish',
                    'iphone-use --session ctrl \\\n tap o1 > outfile',
                    'echo ready\niphone-use connect --device phone > /dev/null'):
            with self.subTest(command=cmd), self.assertRaisesRegex(ValueError, 'MCP control coverage'):
                self.scored(dict(self.shell(''), command=cmd))

    def test_scored_transport_allows_shell_text_and_read_only_commands(self):
        for cmd in ('echo "iphone-use --session control tap o2"',
                    'cat <<EOF\niphone-use --session control tap o2\nEOF',
                    'sh preflight.sh --source && shasum -a 256 "$IPHONE_USE_CLI"',
                    '/bin/zsh -lc \'iphone-use --session control inspect o2 --query tap\'',
                    'iphone-use devices && "$IPHONE_USE_CLI" --session id apps --query connect',
                    'iphone-use --session control tap --help'):
            with self.subTest(command=cmd):
                self.scored(dict(self.shell(''), command=cmd))

    def test_scored_transport_preserves_auxiliary_queries_and_known_receipt_reads(self):
        self.connect['result']['result']['backend'] = 'apple-native'
        receipt = dict(session='control', ok=False, id='native-1', outcome='unknown',
                       result=dict(preInputChecks=[{}]))
        files = dict(receipt=self.archive_receipt('tap', receipt))
        call = self.item('tap', id='native-1', outcome='unknown', result={}, artifacts=files)
        call['result']['ok'] = False
        cached = dict(session='control', result=dict(observation='o2', query='test'))
        self.archive_receipt('inspect', cached)
        self.archive_receipt('apps', dict(session='control', result=dict(apps=[])))
        self.scored(call, self.shell(receipt), self.shell('observation=o2 refs=current'),
                    self.shell(cached), self.shell('iPhone-use CLI: development'),
                    self.shell(dict(ok=True, result=dict(devices=[]))))
        call['result']['id'] = 'native-2'
        with self.assertRaisesRegex(ValueError, 'MCP control coverage'):
            self.scored(call)

    def test_scored_transport_checks_archived_disconnect_cleanup(self):
        reply = self.disconnect['result']
        reply['id'] = 'close'
        result = reply['result']
        result.update(reason='disconnect', requestID='close')
        raw = dict(reply)
        reply.update(agentSummary={'automaticReplayAllowed': False},
                     artifacts=dict(receipt=self.archive_receipt('disconnect', raw)))
        self.scored()

        for cleanup in [dict(self.cleanup, releaseUncertain=True), dict(self.cleanup, shutdownAcknowledged=False),
                        dict(self.cleanup, connectionsClosed=False), dict(self.cleanup, releaseUncertain=0),
                        dict(self.cleanup, shutdownAcknowledged=1),
                        dict(shutdownAcknowledged=True, releaseUncertain=False)]:
            with self.subTest(cleanup=cleanup):
                self.record['evidence'].pop()
                self.archive_receipt('disconnect', dict(raw, result=dict(result, cleanup=cleanup)))
                with self.assertRaisesRegex(ValueError, 'MCP control coverage'):
                    self.scored()

    def test_scored_transport_binds_raw_session_and_prevents_receipt_reuse(self):
        files = dict(receipt=self.archive_receipt('action', dict(session='other', ok=True, outcome='completed')))
        call = self.item('tap', outcome='completed', artifacts=files)
        with self.assertRaisesRegex(ValueError, 'MCP control coverage'):
            self.scored(call)
        files['receipt'] = self.archive_receipt('correct', call['result'])
        self.record['evidence'].pop(-2)
        with self.assertRaisesRegex(ValueError, 'MCP control coverage'):
            self.scored(call, call)

    def test_refused_action_can_only_be_preserved_inside_a_task(self):
        refused = self.item('tap')
        refused.update(result=None, error=dict(message='This action was rejected by the user'))
        self.assertEqual(self.check(self.connect, self.observe, refused, self.disconnect), ('phone', []))
        with self.assertRaises(ValueError):
            self.check(self.connect, refused, self.observe, self.disconnect, first=False)

    def test_reject_identity_release_and_evidence_mismatches(self):
        c, o, d = self.connect, self.observe, self.disconnect
        for obj, key, value in [(c['result'], 'reused', True), (c['result']['lifecycle'], 'ownership', 'borrowed'),
                                (o['arguments'], 'session', 'wrong'), (o['result'], 'session', 'wrong'),
                                (d['result']['result']['backend'], 'sessionGeneration', 'other'),
                                (self.cleanup, 'shutdownAcknowledged', False),
                                (self.cleanup, 'connectionsClosed', False), (self.cleanup, 'releaseUncertain', True),
                                (self.meta, 'deviceID', 'other'), (self.meta, 'sessionGeneration', 'stale'),
                                (self.meta, 'axStatus', 'partial'), (self.meta, 'sourceTruncated', True),
                                (self.meta, 'axApplicationBundleId', 'other'), (self.meta, 'sourceBundleId', 'other'),
                                (self.snapshot, 'observation', 'o1'), (self.snapshot, 'nodes', [])]:
            old, obj[key] = obj[key], value
            self.save_frame()
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.check(c, o, d)
            obj[key] = old
        self.save_frame()
        image = self.folder/'screenshot.png'
        image.write_bytes(b'\x89PNG\r\n\x1a\nother')
        with self.assertRaises(ValueError):
            self.check(c, o, d)
        image.unlink()
        with self.assertRaises(ValueError):
            self.check(c, o, d)
