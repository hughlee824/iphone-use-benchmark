"""Exercise real operator boundaries and replay using only temporary evidence."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from benchmark import managed
from benchmark.evidence import archive


HOME = 'com.apple.springboard'
APP = 'example.notes'


class ManagedTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.workspace, self.session = root/'work', root/'session'
        self.workspace.mkdir()
        self.session.mkdir()
        self.folder = self.workspace/'evidence'
        self.cli = root/'cli'
        self.cli.write_bytes(b'fixture')
        self.record = dict(session_id='thread', workspace=str(self.workspace),
                           iphone_use_config_before=dict(saved_mode='standard'))
        self.env = managed.Environment('phone', self.cli, hashlib.sha256(b'fixture').hexdigest(),
                                       ['Notes'], None, {})
        self.calls = []
        self.devices = [dict(id='phone', connection=dict(transport='wired'))]
        self.borrowed = self.bad_release = self.lost_home = self.blocked_home = False
        self.initial_app = HOME
        mock = patch.object(managed.subprocess, 'run', side_effect=self.run_cli)
        mock.start()
        self.addCleanup(mock.stop)

    def evidence(self, reply, ref=None, app=HOME, generation='gen'):
        folder = self.folder/(ref or str(len(self.calls)))
        folder.mkdir(parents=True)
        receipt = folder/'receipt.json'
        receipt.write_text(json.dumps(reply))
        files = {'receipt': str(receipt)}
        if ref:
            meta = dict(deviceID='phone', sessionGeneration=generation, axStatus='available',
                        sourceTruncated=False, axApplicationBundleId=app, sourceBundleId=app)
            (folder/'snapshot.json').write_text(json.dumps(dict(observation=ref, metadata=meta, nodes=[{}])))
            (folder/'screenshot.png').write_bytes(b'\x89PNG\r\n\x1a\nframe')
            files.update(snapshot=str(folder/'snapshot.json'), screenshot=str(folder/'screenshot.png'))
        return dict(reply, receipt=str(receipt), artifacts=files)

    def run_cli(self, argv, **kwargs):
        self.assertEqual(argv[0], str(self.cli))
        self.assertTrue(kwargs['start_new_session'])
        args = argv[1:]
        if args[0] == '--session':
            self.assertEqual(args[1], 'control')
            args = args[2:]
        tool = args[0]
        self.calls.append(tool)
        if tool == '--version':
            return subprocess.CompletedProcess(argv, 0, b'development\n')
        if tool == 'devices':
            return subprocess.CompletedProcess(argv, 0, json.dumps(dict(ok=True, result=dict(devices=self.devices))).encode())
        self.assertEqual(args[args.index('--evidence-dir')+1], str(self.folder))
        reply = dict(session='control', ok=True, mode='standard', id='request')
        ref, app = None, HOME
        if tool == 'connect':
            self.assertGreater(kwargs['timeout'], 150)
            self.assertNotIn('--reuse', args)
            self.assertEqual(args[args.index('--device')+1], 'phone')
            reply.update(device='phone', hostPid=17, reused=self.borrowed,
                         lifecycle=dict(ownership='borrowed' if self.borrowed else 'created',
                                        disconnectOnFinish=not self.borrowed),
                         result=dict(deviceID='phone', sessionGeneration='gen', controlAvailable=True))
        elif tool == 'observe':
            ref, app = ('o1', self.initial_app) if 'home' not in self.calls else ('o4', HOME)
            reply.update(result=dict(observation=ref, refs='current'))
        elif tool == 'apps':
            matches = [dict(name='Notes Extra', bundleId='other'), dict(name='Notes', bundleId=APP)]
            reply.update(result=dict(apps=matches, nextOffset=None, total=2, offset=0))
        elif tool == 'home':
            self.assertIn('--observe', args)
            ref = 'o3'
            obs = dict(ok=True, result=dict(observation=ref, refs='current'))
            result = dict(button='home', sourceObservationID=args[1], afterObservationID=ref,
                          buttonReleaseQueued=True, transportStatus='sent')
            action = dict(session='control', ok=False, outcome='unknown', result=result, observation=obs,
                          error=dict(code='transport_lost' if self.lost_home else 'native_input_unacknowledged'))
            if self.blocked_home:
                action.update(outcome='not_dispatched', error=dict(code='stale_observation'),
                              result=dict(sourceObservationID=args[1], rejectedObservationID=ref))
            reply = dict(session='control', ok=False, action=action, observation=obs)
        else:
            self.assertEqual(tool, 'disconnect')
            cleanup = dict(shutdownAcknowledged=True, connectionsClosed=True, releaseUncertain=self.bad_release)
            reply.update(result=dict(reason='disconnect', requestID='request', hostPid=17, session='control',
                                     backend=dict(deviceID='phone', sessionGeneration='gen'), cleanup=cleanup))
        data = self.evidence(reply, ref, app)
        return subprocess.CompletedProcess(argv, int(not reply['ok']), json.dumps(data).encode())

    def operate(self, session='control', generation='gen', rejected=False, already_open=False, sent_tap=False,
                tap_error='native_input_unacknowledged', tap_transport='sent'):
        if already_open or sent_tap:
            self.initial_app = APP
        try:
            self.env.begin(self.workspace, self.record)
            info = json.loads((self.workspace/'environment.json').read_text())
            self.assertEqual(info['bundle_ids'], {'Notes': APP})
            self.assertEqual(info['current_app'], self.initial_app)
            events = [dict(type='thread.started', thread_id='thread')]
            if not already_open:
                args = dict(session=session, cli_path=str(self.cli), evidence_dir=str(self.folder), bundle_id=APP)
                item = dict(type='mcp_tool_call', id='call', server='iphone-use', tool='open', arguments=args)
                if sent_tap:
                    item['tool'] = 'tap'
                    del args['bundle_id']
                    args.update(reference='o1', x=10, y=20)
                events.append(dict(type='item.started', item=item))
                if rejected:
                    result = dict(status='failed', error=dict(message='This action was rejected by the user'), result=None)
                else:
                    obs = dict(ok=True, result=dict(observation='o2', refs='current'))
                    action = dict(session='control', ok=True, outcome='completed', result=dict(bundleId=APP))
                    if sent_tap:
                        action.update(ok=False, outcome='unknown', error=dict(code=tap_error),
                                      result=dict(sourceObservationID='o1', afterObservationID='o2'))
                        if tap_transport is not None:
                            action['result']['transportStatus'] = tap_transport
                        if tap_transport == 'sent':
                            action['result']['contactReleaseQueued'] = True
                    reply = dict(ok=not sent_tap, session='control', action=action, observation=obs)
                    data = self.evidence(reply, 'o2', APP, generation)
                    result = dict(status='failed' if sent_tap else 'completed',
                                  result=dict(content=[dict(type='text', text=json.dumps(data))]))
                events.append(dict(type='item.completed', item=dict(item, **result)))
            (self.session/'events.jsonl').write_text(''.join(json.dumps(e)+'\n' for e in events))
            (self.session/'event-times.jsonl').write_text(''.join(
                json.dumps(dict(line=i, elapsed_s=i))+'\n' for i in range(1, len(events)+1)))
            self.env.finish(self.session, self.record)
        finally:
            self.env.release()
        self.record['evidence'] = archive(self.workspace, self.session)
        return managed.check(self.session, self.record)

    def test_unacknowledged_home_uses_latest_frame_once_then_independent_observation(self):
        self.assertEqual(self.operate(), ('phone', [APP]))
        self.assertEqual(self.calls, ['--version', 'devices', 'connect', 'observe', 'apps',
                                      'home', 'observe', 'disconnect'])
        data = json.loads((self.session/'evidence/o3/receipt.json').read_text())
        self.assertEqual(data['action']['result']['sourceObservationID'], 'o2')
        (self.session/'evidence/o4/screenshot.png').write_bytes(b'changed')
        with self.assertRaises(ValueError):
            managed.check(self.session, self.record)

    def test_sent_tap_keeps_original_outcome_and_current_frame_for_home(self):
        self.assertEqual(self.operate(sent_tap=True), ('phone', [APP, APP]))
        self.assertEqual(self.calls.count('home'), 1)
        self.assertNotIn('tap', self.calls)
        tap = json.loads((self.session/'evidence/o2/receipt.json').read_text())
        self.assertEqual(tap['action']['outcome'], 'unknown')
        home = json.loads((self.session/'evidence/o3/receipt.json').read_text())
        self.assertEqual(home['action']['result']['sourceObservationID'], 'o2')

    def test_uncertain_input_with_valid_frame_stops_before_home_and_releases(self):
        self.assert_blocked(sent_tap=True, tap_error='native_input_uncertain', tap_transport='uncertain')
        self.assertEqual(self.calls[-1], 'disconnect')
        self.assertTrue(self.env.trace['released'])

    def test_unknown_input_requires_explicit_sent_transport(self):
        self.assert_blocked(sent_tap=True, tap_transport=None)

    def test_replay_rejects_other_unknown_errors_even_with_sent_transport(self):
        self.operate(sent_tap=True)
        events = self.session/'events.jsonl'
        events.write_text(events.read_text().replace('native_input_unacknowledged', 'native_input_uncertain'))
        with self.assertRaisesRegex(ValueError, 'unconfirmed_operator_action'):
            managed.check(self.session, self.record)

    def test_previous_index_is_bound_to_recorded_frames(self):
        self.operate()
        frames = managed.previous_frames(self.session, self.record)
        self.assertEqual(frames, [dict(tool='open', observation='o2', folder=str(self.session/'evidence/o2'))])
        (self.session/'evidence/o2/receipt.json').write_text('{}')
        with self.assertRaisesRegex(ValueError, 'Artifact changed'):
            managed.previous_frames(self.session, self.record)

    def test_operator_can_confirm_current_app_without_open(self):
        self.assertEqual(self.operate(already_open=True), ('phone', [APP]))

    def test_interrupt_during_connect_collects_receipt_and_releases_without_home(self):
        with self.assertRaisesRegex(ValueError, 'interrupted_setup'):
            try:
                self.env.begin(self.workspace, self.record, stopping=lambda: 'connect' in self.calls)
            finally:
                self.env.release()
        self.assertEqual(self.calls, ['--version', 'devices', 'connect', 'disconnect'])
        self.assertTrue(self.env.trace['released'])

    def test_missing_target_never_returns_to_home(self):
        self.env.apps = ['unrecognized']
        self.assert_blocked()

    def test_wrong_home_observation_invalidates_boundary(self):
        self.operate()
        file = self.session/'evidence/o4/snapshot.json'
        data = json.loads(file.read_text())
        data['nodes'] = [{'role': 'alert'}]
        file.write_text(json.dumps(data))
        for entry in self.record['evidence']:
            if entry['path'] == 'o4/snapshot.json':
                entry['sha256'] = hashlib.sha256(file.read_bytes()).hexdigest()
        with self.assertRaisesRegex(ValueError, 'overlay'):
            managed.check(self.session, self.record)

    def test_borrowed_connection_is_never_released(self):
        self.borrowed = True
        with self.assertRaises(ValueError):
            self.operate()
        self.assertNotIn('disconnect', self.calls)
        self.assertNotIn('observe', self.calls)

    def assert_blocked(self, **kwargs):
        with self.assertRaises(ValueError):
            self.operate(**kwargs)
        self.assertNotIn('home', self.calls)
        self.assertEqual(self.calls.count('disconnect'), 1)

    def test_wrong_operator_session(self):
        self.assert_blocked(session='other')

    def test_stale_operator_frame(self):
        self.assert_blocked(generation='old')

    def test_approval_refusal(self):
        self.assert_blocked(rejected=True)

    def test_stale_home_stops_without_replay_and_releases_its_connection(self):
        self.blocked_home = True
        with self.assertRaisesRegex(ValueError, '^home_not_dispatched$'):
            self.operate()
        self.assertEqual(self.calls[-2:], ['home', 'disconnect'])
        self.assertEqual(self.calls.count('home'), 1)
        self.assertTrue(self.env.trace['released'])

    def test_unexpected_unknown_home_never_replays(self):
        self.lost_home = True
        with self.assertRaises(ValueError):
            self.operate()
        self.assertEqual(self.calls.count('home'), 1)
        self.assertEqual(self.calls.count('disconnect'), 1)

    def test_failed_release_stays_unconfirmed_even_after_finally(self):
        self.bad_release = True
        with self.assertRaises(ValueError):
            self.operate()
        self.env.release()
        self.assertFalse(self.record['executor']['released'])
        self.assertEqual(self.calls.count('disconnect'), 1)

    def test_managed_connect_pins_wired_target_among_other_devices(self):
        self.devices.insert(0, dict(id='nearby', connection=dict(transport='localNetwork', tunnelState='disconnected')))
        self.devices.append(dict(id='other', connection=dict(transport='wired')))
        self.assertEqual(self.operate(), ('phone', [APP]))
        self.assertEqual(self.calls.count('connect'), 1)

    def test_managed_target_cannot_be_replaced_by_another_wired_phone(self):
        other = dict(id='other', connection=dict(transport='wired'))
        for target in ([], [dict(id='phone', connection=dict(transport=None, tunnelState='unavailable'))],
                       [dict(id='phone', connection=dict(transport='sameMachine'))],
                       [dict(id='phone', connection=dict(transport='localNetwork'))]):
            self.devices = [other, *target]
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.operate()
        self.assertNotIn('connect', self.calls)

    def test_managed_device_id_must_match_exactly_one_reachable_device(self):
        for transport in ('wired', 'localNetwork'):
            duplicate = dict(id='phone', connection=dict(transport=transport))
            discovery = dict(result=dict(devices=[*self.devices, duplicate]))
            with self.subTest(transport=transport), self.assertRaisesRegex(ValueError, 'expected_one'):
                managed.select_device(discovery, 'phone', wired=True)

    def test_automatic_selection_still_requires_a_single_reachable_device(self):
        devices = [*self.devices, dict(id='offline', connection=dict(transport=None, tunnelState='unavailable')),
                   dict(id='local', connection=dict(transport='sameMachine'))]
        discovery = dict(result=dict(devices=devices))
        self.assertEqual(managed.select_device(discovery), 'phone')
        devices.append(dict(id='other', connection=dict(transport='localNetwork', tunnelState='disconnected')))
        for expected in (None, 'phone'):
            with self.subTest(expected=expected), self.assertRaisesRegex(ValueError, 'expected_one'):
                managed.select_device(discovery, expected)

    def test_initial_evidence_cannot_end_on_a_pre_reset_view_of_the_same_app(self):
        from benchmark import isolation
        self.initial_app = APP
        self.operate()
        self.record['agent_report'] = dict(setup_frames='T01 o1')
        with self.assertRaisesRegex(ValueError, 'unbound_setup_frames'):
            isolation.setup_evidence(self.session, self.record, 'T01', 'Notes')
        self.record['agent_report']['setup_frames'] = 'T01 o1 o2'
        self.assertEqual(len(isolation.setup_evidence(self.session, self.record, 'T01', 'Notes')), 2)

    def test_initial_evidence_requires_the_right_task_app_and_archive(self):
        from benchmark import isolation
        self.operate()
        def select(marker, expected="Notes"):
            self.record['agent_report'] = dict(setup_frames=marker)
            return isolation.setup_evidence(self.session, self.record, 'T01', expected)
        self.assertEqual(select('T01 o2'), [([{}], b'\x89PNG\r\n\x1a\nframe')])
        for bad in ('', 'T01', 'T02 o2', 'T01 o1', 'T01 o4', 'T01 o2 o2', 'T01 o9', 'T01 ../../o2'):
            with self.subTest(marker=bad), self.assertRaises(ValueError):
                select(bad)
        with self.assertRaises((ValueError, KeyError)):
            select('T01 o2', 'other.app')
        (self.session/'evidence/o2/screenshot.png').write_bytes(b'changed')
        with self.assertRaisesRegex(ValueError, 'Artifact changed'):
            select('T01 o2')
