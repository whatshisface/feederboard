"""Selected-aircraft trail cursors send only retained-history changes."""
import itertools
import json
import unittest
from unittest.mock import patch

from feederboard.core.trails import TrailDeltas
import test_control


def apply(old, delta):
    if delta['reset']:
        return list(delta['points'])
    result = list(old)[delta['remove_prefix']:]
    if delta['remove_suffix']:
        del result[-delta['remove_suffix']:]
    return result + list(delta['points'])


class TrailDeltaTests(unittest.TestCase):
    def test_append_prune_and_replace_moving_endpoint_without_full_history(self):
        store = TrailDeltas()
        old = [(1, 1), (2, 2), (3, 3)]
        store.publish({'ABC123': old})
        first = store.delta('ABC123')
        self.assertTrue(first['reset'])
        unchanged = store.delta('ABC123', first['cursor'])
        self.assertEqual(unchanged, dict(cursor=first['cursor'], reset=False,
                                       remove_prefix=0, remove_suffix=0, points=[]))
        current = [(2, 2), (4, 4), (5, 5)]
        store.publish({'ABC123': current})
        delta = store.delta('ABC123', first['cursor'])
        self.assertFalse(delta['reset'])
        self.assertEqual((delta['remove_prefix'], delta['remove_suffix']), (1, 1))
        self.assertEqual(delta['points'], [(4, 4), (5, 5)])
        self.assertEqual(apply(old, delta), current)

    def test_all_short_repeated_coordinate_sequences_reconstruct_exactly(self):
        sequences = [list(items) for length in range(4)
                     for items in itertools.product([(1, 1), (2, 2)], repeat=length)]
        for old, current in itertools.product(sequences, repeat=2):
            store = TrailDeltas()
            store.publish({'ABC123': old})
            first = store.delta('ABC123')
            store.publish({'ABC123': current})
            self.assertEqual(apply(old, store.delta('ABC123', first['cursor'])), current)

    def test_expiry_restart_cross_aircraft_and_disappearance(self):
        store = TrailDeltas(history_limit=2)
        store.publish({'ABC123': [(1, 1)], 'DEF456': [(2, 2)]})
        first = store.delta('ABC123')['cursor']
        self.assertTrue(store.delta('DEF456', first)['reset'])
        store.publish({'ABC123': [(3, 3)]})
        store.delta('ABC123')
        self.assertTrue(store.delta('ABC123', first)['reset'])
        self.assertLessEqual(len(store.history), 2)
        restarted = TrailDeltas()
        restarted.publish({'ABC123': [(3, 3)]})
        self.assertTrue(restarted.delta('ABC123', first)['reset'])
        store.publish({})
        with self.assertRaises(KeyError):
            store.delta('ABC123', first)

    def test_all_cached_points_bounded_and_invalid_coordinates_removed(self):
        store = TrailDeltas()
        store.publish({'ABC123': [(1, 1)] * 70 + [(float('nan'), 0), (91, 0)]})
        result = store.delta('ABC123')
        self.assertEqual(len(result['points']), 62)
        json.dumps(result, allow_nan=False)


class TrailHttpTests(unittest.TestCase):
    setUp = test_control.WebTests.setUp
    request = test_control.WebTests.request

    # Reuse the existing real local HTTP fixture.
    def test_authenticated_delta_endpoint_and_no_state_trail_payload(self):
        self.control.publish({'trail_api_version': 1}, trails={'ABC123': [(1, 2), (3, 4)]})
        with patch('feederboard.core.providers.urlopen') as provider:
            code, body = self.request('/api/flights/abc123/trail')
            provider.assert_not_called()
        self.assertEqual(code, 200)
        first = json.loads(body)
        self.assertEqual(first['points'], [[1, 2], [3, 4]])
        self.assertNotIn('test-token', body)
        code, body = self.request('/api/flights/ABC123/trail?cursor=' + first['cursor'])
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)['points'], [])
        self.assertEqual(self.request('/api/flights/ABC123/trail', headers={'Authorization': ''})[0], 401)
        self.assertEqual(self.request('/api/flights/DEF456/trail')[0], 404)
        self.assertEqual(self.request('/api/flights/ABC123/trail?cursor=a&cursor=b')[0], 400)
        self.assertEqual(self.request('/api/flights/ABC123/trail?cursor=' + 'a' * 129)[0], 400)
        self.assertEqual(self.request('/api/flights/ABC123/trail?other=x')[0], 400)
        state = json.loads(self.request('/api/state')[1])
        self.assertEqual(state['status'], {'trail_api_version': 1})
        self.assertNotIn('points', state['status'])
