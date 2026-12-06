"""Business checks for the narrow-walk dual-team release.

The provided ``walk_fixture.py exercise`` drives the real two-process
topology (independent dispatch/field databases over HTTP).  These tests add
contract-level coverage for validation, error mapping, the safety planner
edge cases and the departure arrival gate.
"""
import json
import os
import unittest

from tests.fixture import GuideCase, ROOT
import walk_fixture as wf


def narrow_sample():
    return json.loads((ROOT / 'samples' / 'narrow-walk.json').read_text(encoding='utf-8'))


class NarrowWalkContractTests(GuideCase):
    def setUp(self):
        super().setUp()
        self.sample = narrow_sample()
        self.sample, self.cards = wf.open_day(self.server)

    def post(self, path, body):
        return self.ok('POST', path, body)

    def test_pair_registration_shape_replay_and_single_pair_per_session(self):
        teams = [{'card_id': self.cards[label], 'route': route}
                 for label, route in zip(('A', 'B'), self.sample['conflict'])]
        body = {'session_id': 'day', 'pair_id': 'pair', 'teams': teams}
        pair = self.post('/walk-pairs', body)
        self.assertEqual(set(pair), {'session_id', 'pair_id', 'teams', 'positions'})
        self.assertEqual(pair['positions'], {
            self.cards['A']: 'E', self.cards['B']: 'S'})
        self.assertEqual(self.post('/walk-pairs', body), pair)
        changed = {**body, 'teams': [teams[0], {**teams[1], 'route': ['S', 'Y', 'W']}]}
        self.error(409, 'POST', '/walk-pairs', changed, code='request_conflict')
        second = {'session_id': 'day', 'pair_id': 'pair-2', 'teams': teams}
        self.error(409, 'POST', '/walk-pairs', second, code='session_pair_exists')

    def test_pair_validation_and_unknown_references(self):
        good = [{'card_id': self.cards['A'], 'route': ['E', 'X', 'Y', 'W']},
                {'card_id': self.cards['B'], 'route': ['S', 'Y', 'X', 'W']}]
        self.error(404, 'POST', '/walk-pairs',
                   {'session_id': 'ghost', 'pair_id': 'p', 'teams': good},
                   code='session_not_found')
        self.error(404, 'POST', '/walk-pairs',
                   {'session_id': 'day', 'pair_id': 'p',
                    'teams': [{'card_id': 'card-ghost', 'route': good[0]['route']}, good[1]]},
                   code='card_not_found')
        self.error(400, 'POST', '/walk-pairs',
                   {'session_id': 'day', 'pair_id': 'p', 'teams': good[:1]})
        bad_route = [{'card_id': self.cards['A'], 'route': ['E', 'Y', 'W']},
                     {'card_id': self.cards['B'], 'route': good[1]['route']}]
        self.error(409, 'POST', '/walk-pairs',
                   {'session_id': 'day', 'pair_id': 'p-bad-link', 'teams': bad_route},
                   code='route_invalid_link')
        repeated = [{'card_id': self.cards['A'], 'route': ['E', 'X', 'X', 'W']},
                    {'card_id': self.cards['B'], 'route': good[1]['route']}]
        self.error(409, 'POST', '/walk-pairs',
                   {'session_id': 'day', 'pair_id': 'p-cycle', 'teams': repeated},
                   code='route_repeated_stop')
        same_start = [{'card_id': self.cards['A'], 'route': ['E', 'X', 'W']},
                      {'card_id': self.cards['B'], 'route': ['E', 'X', 'Y', 'W']}]
        self.error(409, 'POST', '/walk-pairs',
                   {'session_id': 'day', 'pair_id': 'p-start', 'teams': same_start},
                   code='same_route_start')

    def test_wave_error_mapping_and_query_does_not_advance(self):
        wf.register_pair(self.server, self.sample, self.cards, 'conflict')
        self.error(404, 'POST', '/move-waves',
                   {'pair_id': 'ghost', 'wave_id': 'w', 'cards': list(self.cards.values())},
                   code='pair_not_found')
        self.error(404, 'GET', '/move-waves/missing', code='move_wave_not_found')
        self.error(404, 'GET', '/field-waves/missing', code='field_wave_not_found')
        self.error(404, 'POST', '/field-moves',
                   {'wave_id': 'missing', 'move_id': 'm1', 'card_id': self.cards['A'],
                    'outcome': 'moved'}, code='field_wave_not_found')
        self.error(400, 'POST', '/move-waves',
                   {'pair_id': 'pair', 'wave_id': 'w-bad', 'cards': []})
        self.error(400, 'POST', '/move-waves',
                   {'pair_id': 'pair', 'wave_id': 'w-bad',
                    'cards': [self.cards['A'], self.cards['B'], self.cards['A']]})
        wave = self.post('/move-waves',
                         {'pair_id': 'pair', 'wave_id': 'w1', 'cards': list(self.cards.values())})
        self.assertEqual(wave['policy'], 'dispatch')
        self.assertEqual(wave['mode'], 'all')
        self.assertEqual(len(wave['authorized']), 1)
        self.assertEqual(wave['authorized'][0],
                         {'card_id': self.cards['A'], 'from': 'E', 'to': 'X'})
        view = self.ok('GET', '/move-waves/w1')
        self.assertEqual(view['pending_cards'], [self.cards['A']])
        # Querying again changes nothing.
        self.assertEqual(self.ok('GET', '/move-waves/w1')['reports'], [])
        # A new wave while the round is unsettled waits for the terminals (202).
        self.error(202, 'POST', '/move-waves',
                   {'pair_id': 'pair', 'wave_id': 'w2', 'cards': [self.cards['A']]},
                   code='wave_terminals_pending')
        # The refused 202 request did not consume w2: same id/params succeed later.
        self.error(409, 'POST', '/move-reports', {
            'wave_id': 'w1',
            'report': {'pair_id': 'pair', 'wave_id': 'w2', 'card_id': self.cards['A'],
                       'move_id': 'x', 'outcome': 'moved', 'from': 'E', 'to': 'X'}})
        self.error(409, 'POST', '/move-reports', {
            'wave_id': 'w1',
            'report': {'pair_id': 'pair', 'wave_id': 'w1', 'card_id': self.cards['B'],
                       'move_id': 'x', 'outcome': 'moved', 'from': 'S', 'to': 'Y'}})

    def test_full_crossed_flow_on_one_server_with_departure_gate(self):
        wf.register_pair(self.server, self.sample, self.cards, 'conflict')
        winner, loser = self.cards['A'], self.cards['B']
        # Arrival is not verified yet: the original exit must answer 202 and
        # keep the pending count unchanged.
        denied = self.error(202, 'POST', '/departures',
                            {'departure_id': 'out-A', 'session_id': 'day', 'card_id': winner},
                            code='walk_arrival_pending')
        self.assertIn('promised_hall', denied)
        self.assertEqual(self.stop('day')['pending_cards'], [winner, loser])
        # Drive the dispatch-designated team through its whole route.
        wave = wf.issue_wave(self.server, self.server, 'w1', [winner])
        self.assertEqual([s['card_id'] for s in wave['authorized']], [winner])
        receipt = self.ok('POST', '/field-moves', wf.move_body('w1', winner))
        wf.report(self.server, 'w1', receipt)
        self.error(202, 'POST', '/departures',
                   {'departure_id': 'out-A', 'session_id': 'day', 'card_id': winner},
                   code='walk_arrival_pending')
        for index, card in enumerate((winner, winner, loser, loser, loser), start=2):
            wave_id = f'w{index}'
            wf.issue_wave(self.server, self.server, wave_id, [card])
            move = self.ok('POST', '/field-moves', wf.move_body(wave_id, card))
            wf.report(self.server, wave_id, move)
        result = self.depart('day', winner, 'out-A')
        self.assertEqual(result['remaining'], 1)
        self.assertEqual(self.depart('day', loser, 'out-B')['remaining'], 0)
        book = self.close_book('day', 'book')
        self.assertEqual(book['card_count'], 2)
        self.assertEqual(self.ok('GET', '/closures/book'), book)

    def test_compatible_routes_allow_both_orders_and_stayed_terminal(self):
        wf.register_pair(self.server, self.sample, self.cards, 'compatible')
        first, second = self.cards['A'], self.cards['B']
        wave = wf.issue_wave(self.server, self.server, 'w1', [first, second])
        self.assertEqual(wave['mode'], 'all')
        self.assertEqual({s['card_id'] for s in wave['authorized']}, {first, second})
        early = self.ok('POST', '/field-moves', wf.move_body('w1', first))
        late = self.ok('POST', '/field-moves', wf.move_body('w1', second))
        wf.report(self.server, 'w1', late)
        pending = self.ok('GET', '/move-waves/w1')
        self.assertEqual(pending['pending_cards'], [first])
        wf.report(self.server, 'w1', early)
        w2 = wf.issue_wave(self.server, self.server, 'w2', [first, second])
        self.assertEqual(w2['mode'], 'all')
        arrived = self.ok('POST', '/field-moves', wf.move_body('w2', first))
        stayed = self.ok('POST', '/field-moves',
                         wf.move_body('w2', second, outcome='stayed'))
        wf.report(self.server, 'w2', arrived)
        self.assertEqual(self.depart('day', first, 'out-first')['remaining'], 1)
        self.error(202, 'POST', '/departures',
                   {'departure_id': 'out-second', 'session_id': 'day', 'card_id': second},
                   code='walk_arrival_pending')
        wf.report(self.server, 'w2', stayed)
        wf.issue_wave(self.server, self.server, 'w3', [second])
        final = self.ok('POST', '/field-moves', wf.move_body('w3', second))
        wf.report(self.server, 'w3', final)
        self.assertEqual(self.depart('day', second, 'out-second')['remaining'], 0)

    def test_successful_requests_and_reports_replay_after_restart(self):
        teams = [{'card_id': self.cards[label], 'route': route}
                 for label, route in zip(('A', 'B'), self.sample['conflict'])]
        body = {'session_id': 'day', 'pair_id': 'pair', 'teams': teams}
        pair = self.post('/walk-pairs', body)
        wave = self.post('/move-waves',
                         {'pair_id': 'pair', 'wave_id': 'w1',
                          'cards': [self.cards['A'], self.cards['B']]})
        self.ok('POST', '/field-waves', {'permit': wave['permit']})
        winner = wave['authorized'][0]['card_id']
        receipt = self.ok('POST', '/field-moves', wf.move_body('w1', winner))
        wf.report(self.server, 'w1', receipt)

        self.server.reopen()
        self.assertEqual(self.post('/walk-pairs', body), pair)
        replayed = self.post('/move-waves',
                             {'pair_id': 'pair', 'wave_id': 'w1',
                              'cards': [self.cards['A'], self.cards['B']]})
        self.assertEqual(replayed, wave)
        view = self.ok('GET', '/move-waves/w1')
        self.assertEqual(view['reports'], [receipt])
        duplicate = self.ok('POST', '/move-reports', {'wave_id': 'w1', 'report': receipt})
        self.assertEqual(duplicate['report'], receipt)
        field_view = self.ok('GET', '/field-waves/w1')
        self.assertEqual(field_view['reports'], [receipt])

    def test_field_first_move_exclusion_and_stayed_does_not_preempt(self):
        permit = {
            'kind': 'narrow-walk-permit', 'version': 1, 'pair_id': 'pair', 'wave_id': 'f1',
            'policy': 'field', 'mode': 'first_move',
            'authorized': [{'card_id': self.cards['A'], 'from': 'E', 'to': 'X'},
                            {'card_id': self.cards['B'], 'from': 'S', 'to': 'Y'}],
        }
        installed = self.ok('POST', '/field-waves', {'permit': permit})
        self.assertEqual(installed, {'wave_id': 'f1'})
        self.assertEqual(self.ok('POST', '/field-waves', {'permit': permit}), installed)
        moved_a = self.ok('POST', '/field-moves',
                          {'wave_id': 'f1', 'move_id': 'f1-a', 'card_id': self.cards['A'],
                           'outcome': 'moved'})
        reports = self.ok('GET', '/field-waves/f1')['reports']
        self.assertEqual({(r['card_id'], r['outcome'], r['move_id']) for r in reports},
                         {(self.cards['A'], 'moved', 'f1-a'),
                          (self.cards['B'], 'excluded', None)})
        replay_command = {'wave_id': 'f1', 'move_id': 'f1-a', 'card_id': self.cards['A'],
                           'outcome': 'moved'}
        self.assertEqual(self.ok('POST', '/field-moves', replay_command), moved_a)
        self.error(409, 'POST', '/field-moves',
                   {'wave_id': 'f1', 'move_id': 'f1-a-other', 'card_id': self.cards['A'],
                    'outcome': 'moved'}, code='move_already_recorded')
        self.error(409, 'POST', '/field-moves',
                   {'wave_id': 'f1', 'move_id': 'f1-b', 'card_id': self.cards['B'],
                    'outcome': 'moved'}, code='move_excluded')

        stayed_first = {**permit, 'wave_id': 'f2'}
        self.ok('POST', '/field-waves', {'permit': stayed_first})
        stayed_b = self.ok('POST', '/field-moves',
                           {'wave_id': 'f2', 'move_id': 'f2-b', 'card_id': self.cards['B'],
                            'outcome': 'stayed'})
        self.assertEqual(self.ok('GET', '/field-waves/f2')['reports'], [stayed_b])
        moved_a2 = self.ok('POST', '/field-moves',
                           {'wave_id': 'f2', 'move_id': 'f2-a', 'card_id': self.cards['A'],
                            'outcome': 'moved'})
        reports2 = self.ok('GET', '/field-waves/f2')['reports']
        self.assertEqual({r['card_id'] for r in reports2}, {self.cards['A'], self.cards['B']})
        self.assertNotIn('excluded', {r['outcome'] for r in reports2})
        self.assertEqual(moved_a2['from'], 'E')

    def test_no_feasible_request_refused_and_id_not_consumed(self):
        # Custom tiny network: A's first step E->S lands on B's start S while
        # B sits there; B can leave S->W into the hall immediately.
        self.ok('POST', '/maps', {
            'map_id': 'block-map', 'venue_id': 'block',
            'panels': ['E', 'S'], 'halls': ['W'], 'starts': ['E', 'S'],
            'links': [['E', 'S'], ['S', 'W']]})
        release = self.ok('POST', '/routes', {
            'release_id': 'block-blue', 'map_id': 'block-map', 'color': 'blue', 'hall': 'W',
            'arrows': {'E': 'S', 'S': 'W'}})
        for arrow in release['manifest']:
            self.ok('POST', '/installs',
                    {'install_id': f"block-mount-{arrow['panel']}",
                     'release_id': 'block-blue', **arrow})
        self.ok('POST', '/sessions', {'session_id': 'block-day', 'release_id': 'block-blue'})
        card_a = self.issue('block-day', 'a')['card_id']
        card_b = self.issue('block-day', 'b')['card_id']
        pair = self.ok('POST', '/walk-pairs', {'session_id': 'block-day', 'pair_id': 'block-pair',
            'teams': [{'card_id': card_a, 'route': ['E', 'S', 'W']},
                      {'card_id': card_b, 'route': ['S', 'W']}]})
        self.assertEqual(pair['positions'], {card_a: 'E', card_b: 'S'})
        # Only A requested and its destination is occupied: refuse, do not consume id.
        self.error(409, 'POST', '/move-waves',
                   {'pair_id': 'block-pair', 'wave_id': 'w-none', 'cards': [card_a]},
                   code='no_feasible_move')
        self.error(404, 'GET', '/move-waves/w-none', code='move_wave_not_found')
        # Both requested: A alone is blocked, B is feasible -> only B authorized.
        wave = self.ok('POST', '/move-waves',
                       {'pair_id': 'block-pair', 'wave_id': 'w-mix', 'cards': [card_a, card_b]})
        self.assertEqual(wave['mode'], 'all')
        self.assertEqual([s['card_id'] for s in wave['authorized']], [card_b])
        self.assertEqual(wave['authorized'][0]['to'], 'W')
        # Same wave id with changed parameters is a conflict once stored.
        self.error(409, 'POST', '/move-waves',
                   {'pair_id': 'block-pair', 'wave_id': 'w-mix', 'cards': [card_a]},
                   code='request_conflict')


class NarrowWalkTopologyTests(unittest.TestCase):
    """The shipped fixture exercises both independent servers and restarts."""

    def test_shipped_exercise_dispatch_policy(self):
        old = os.environ.get('NARROW_WALK_POLICY')
        os.environ['NARROW_WALK_POLICY'] = 'dispatch'
        try:
            wf.conflict()
            wf.compatible('AB')
            wf.compatible('BA')
        finally:
            if old is None:
                os.environ.pop('NARROW_WALK_POLICY', None)
            else:
                os.environ['NARROW_WALK_POLICY'] = old

    def test_shipped_baseline_two_counters_reopen(self):
        wf.baseline()


if __name__ == '__main__':
    unittest.main()
