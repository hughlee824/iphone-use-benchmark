import json
import unittest

from benchmark.diagnostics import KEYS, aggregate, collect


def call(number, tool, text=None, **fields):
    fields.setdefault('arguments', {'session': 'fixture'})
    result = None if text is None else {'content': [{'type': 'text', 'text': text}]}
    item = dict(id=str(number), type='mcp_tool_call', tool=tool, server='iphone-use',
                result=result, **fields)
    return dict(type='item.completed', item=item)


def screen(n, title='private'):
    return f'obs=o{n}\n[app] notes\n  [e1] text "{title}"\nscreenshot="/tmp/{n}.png"'


def attached(n, accepted=True, stable=False):
    action = dict(result=dict(screenGuard=dict(accepted=accepted)), outcome='unknown')
    observation = dict(result=dict(text=screen(n)), stability=dict(stable=stable))
    return json.dumps(dict(action=action, observation=observation))


class DiagnosticTests(unittest.TestCase):
    def test_nested_receipts_plain_text_and_refused_input(self):
        initial = call(1, 'observe', screen(1))
        nested = call(2, 'tap', json.dumps(call(2, 'tap', attached(2))['item']['result']))
        rejection = call(3, 'type', error={'message': 'This action was rejected due to unacceptable risk.'})
        data = collect([call(0, 'connect', '{}'), initial, nested, rejection, rejection,
                        call(4, 'observe', screen(3)), call(5, 'disconnect', '{}')])
        self.assertEqual(data, dict(calls=5, core_calls=3, actions=1, observations=2, extra_observes=1,
                                    approval_rejections=1, ax_total=3, ax_unavailable=0, unstable=1,
                                    stability_total=1, guard_total=1, guard_rejections=0,
                                    repeat_total=1, repeated_observes=1))
        self.assertNotIn('private', str(data))

    def test_denominators_require_known_fields(self):
        data = collect([call(1, 'observe', 'obs=o1 ax=unavailable'),
                        call(2, 'tap', attached(2, accepted=False, stable=True)),
                        call(3, 'observe', screen(3, 'changed')),
                        call(4, 'observe', screen(4, 'changed')),
                        call(5, 'type', attached(5, accepted=None, stable=0)),
                        call(6, 'observe', 'obs=o6 ax=unavailable'),
                        call(7, 'open', 'invalid JSON')])
        self.assertEqual((data['guard_rejections'], data['guard_total']), (1, 1))
        self.assertEqual((data['unstable'], data['stability_total']), (0, 1))
        self.assertEqual((data['ax_unavailable'], data['ax_total']), (2, 6))
        self.assertEqual((data['repeated_observes'], data['repeat_total']), (0, 1))
        self.assertEqual(data['approval_rejections'], 0)

    def test_observations_start_after_navigation_and_require_known_session_to_compare(self):
        data = collect([call(1, 'open', attached(1), arguments={}),
                        call(2, 'observe', screen(2), arguments={})])
        self.assertEqual(data['observations'], 1)
        self.assertEqual(data['extra_observes'], 0)
        self.assertEqual(data['repeat_total'], 0)

    def test_no_compare_across_sessions(self):
        sample = collect([call(1, 'open', attached(1), arguments={'session': 'a'}),
                          call(2, 'observe', screen(2), arguments={'session': 'b'})])
        self.assertEqual(sample['repeat_total'], 0)

    def test_missing_is_not_zero(self):
        other = call(1, 'tap', attached(1))
        other['item']['server'] = 'other'
        empty = collect([other, dict(call(2, 'tap'), type='item.started')])
        self.assertEqual(empty, dict.fromkeys(KEYS))
        sample = collect([call(1, 'observe', screen(1))])
        self.assertEqual(aggregate([sample, None]), empty)
        self.assertEqual(aggregate([]), empty)
        self.assertEqual(aggregate([sample, sample])['observations'], 2)
        self.assertIsNone(aggregate([sample, {}])['observations'])
        for value in [True, -1, '0']:
            with self.assertRaises(ValueError):
                aggregate([dict(calls=value)])
