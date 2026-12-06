"""Local HTTP fixture for the gallery's dispatch and field counters."""
import argparse
import json
import sys
from contextlib import ExitStack, contextmanager
from http.server import ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from guide.contracts import GuideError
from guide.http import GuideRequestHandler, initialize_database
from guide.walk.field import (
    install_field_wave,
    read_field_wave,
    record_field_move,
)
from tests.fixture import ROOT, ServerProcess


class DispatchHandler(GuideRequestHandler):
    def do_GET(self):
        if urlsplit(self.path).path == '/healthz':
            self._send(200, {'ready': True})
            return
        super().do_GET()


class FieldHandler(DispatchHandler):
    """The independent field counter: only the narrow-walk handover endpoints."""

    def _read_result(self, db, parts):
        if len(parts) == 2 and parts[0] == 'field-waves':
            return read_field_wave(db, parts[1])
        raise GuideError(404, 'endpoint_not_found')

    def _write_result(self, db, parts, body):
        if parts == ['field-waves']:
            return install_field_wave(db, body)
        if parts == ['field-moves']:
            return record_field_move(db, body)
        raise GuideError(404, 'endpoint_not_found')


def serve(args):
    if args.role == 'dispatch':
        initialize_database(args.db)
        handler = DispatchHandler
    else:
        initialize_database(args.db)
        handler = FieldHandler
    with ThreadingHTTPServer((args.host, args.port), handler) as server:
        server.database = args.db
        print(json.dumps({'port': server.server_port}), flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


@contextmanager
def counters():
    with TemporaryDirectory(prefix='gallery-walk-') as directory, ExitStack() as stack:
        servers = []
        for role in ('dispatch', 'field'):
            database = Path(directory) / f'{role}.sqlite'
            server = ServerProcess(database)
            server.command = [sys.executable, '-B', str(__file__), '--role', role,
                              '--db', str(database)]
            stack.callback(server.stop)
            server.start()
            servers.append(server)
        yield tuple(servers)


def call(server, method, path, body=None, *, expected=200):
    status, payload = server.request(method, path, body)
    if status != expected:
        raise AssertionError(f'{method} {path}: expected {expected}, got {status}: {payload}')
    return payload


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def open_day(dispatch):
    sample = json.loads((ROOT / 'samples/narrow-walk.json').read_text(encoding='utf-8'))
    call(dispatch, 'POST', '/maps', sample['map'])
    release = call(dispatch, 'POST', '/routes', sample['release'])
    for arrow in release['manifest']:
        call(dispatch, 'POST', '/installs', {**arrow, 'release_id': release['release_id'],
             'install_id': 'mount-' + arrow['panel']})
    call(dispatch, 'POST', '/sessions', {'session_id': 'day', 'release_id': release['release_id']})
    cards = {label: call(dispatch, 'POST', '/cards', {'session_id': 'day', 'issue_id': label})['card_id']
             for label in ('A', 'B')}
    return sample, cards


def depart(dispatch, card, *, expected=200):
    return call(dispatch, 'POST', '/departures', {'departure_id': 'out-' + card,
                'session_id': 'day', 'card_id': card}, expected=expected)


def close_day(dispatch):
    call(dispatch, 'POST', '/sessions/day/stop', {})
    return call(dispatch, 'POST', '/closures', {'session_id': 'day', 'closure_id': 'book'})


def baseline():
    with counters() as (dispatch, field):
        for server in (dispatch, field):
            require(call(server, 'GET', '/healthz')['ready'], 'counter not ready')
        _, cards = open_day(dispatch)
        depart(dispatch, cards['A'])
        require(depart(dispatch, cards['B'])['remaining'] == 0, cards)
        book = close_day(dispatch)
        dispatch.reopen()
        field.reopen()
        require(call(field, 'GET', '/healthz')['ready'], 'field did not reopen')
        require(call(dispatch, 'GET', '/closures/book') == book and book['card_count'] == 2, book)
        print(json.dumps({'cards': cards, 'book': book['closure_id'], 'count': book['card_count']}))


def register_pair(dispatch, sample, cards, scenario):
    teams = [{'card_id': cards[label], 'route': route}
             for label, route in zip(('A', 'B'), sample[scenario])]
    pair = call(dispatch, 'POST', '/walk-pairs', {'session_id': 'day', 'pair_id': 'pair', 'teams': teams})
    require(pair['positions'] == {team['card_id']: team['route'][0] for team in teams}, pair)


def issue_wave(dispatch, field, wave, cards):
    issued = call(dispatch, 'POST', '/move-waves', {'pair_id': 'pair', 'wave_id': wave, 'cards': cards})
    call(field, 'POST', '/field-waves', {'permit': issued['permit']})
    return issued


def move_body(wave, card, outcome='moved'):
    return {'wave_id': wave, 'card_id': card, 'outcome': outcome, 'move_id': f'{wave}.{card}'}


def report(dispatch, wave, receipt, *, expected=200):
    return call(dispatch, 'POST', '/move-reports', {'wave_id': wave, 'report': receipt}, expected=expected)


def conflict():
    with counters() as (dispatch, field):
        sample, cards = open_day(dispatch)
        register_pair(dispatch, sample, cards, 'conflict')
        depart(dispatch, cards['A'], expected=202)
        wave = issue_wave(dispatch, field, 'w1', list(cards.values()))
        authorized = {step['card_id'] for step in wave['authorized']}
        if wave['policy'] == 'dispatch':
            require(wave['mode'] == 'all' and len(authorized) == 1 and authorized <= set(cards.values()), wave)
            winner = next(iter(authorized))
        else:
            require(wave['policy'] == 'field' and wave['mode'] == 'first_move'
                    and authorized == set(cards.values()), wave)
            winner = cards['B']
        loser = next(card for card in cards.values() if card != winner)
        dispatch.stop()
        if wave['policy'] == 'dispatch' and winner != cards['B']:
            call(field, 'POST', '/field-moves', move_body('w1', loser), expected=409)
        command = move_body('w1', winner)
        field.request('POST', '/field-moves', command, drop_response=True)
        field.reopen()
        reports = call(field, 'GET', '/field-waves/w1')['reports']
        replay = call(field, 'POST', '/field-moves', command)
        expected = {(winner, 'moved')}
        if wave['policy'] == 'field':
            expected.add((loser, 'excluded'))
        require(len(reports) == len(expected) and {(r['card_id'], r['outcome']) for r in reports} == expected, reports)
        require(replay in reports and replay['move_id'] == command['move_id'], replay)
        call(field, 'POST', '/field-moves', move_body('w1', loser), expected=409)
        dispatch.start()
        call(dispatch, 'POST', '/move-waves', {'pair_id': 'pair', 'wave_id': 'w2', 'cards': [winner]}, expected=202)
        depart(dispatch, winner, expected=202)
        for receipt in reversed(reports):
            report(dispatch, 'w1', receipt)
        for index, card in enumerate((winner, winner, loser, loser, loser), start=2):
            wave_id = f'w{index}'
            issue_wave(dispatch, field, wave_id, [card])
            receipt = call(field, 'POST', '/field-moves', move_body(wave_id, card))
            report(dispatch, wave_id, receipt)
        require(depart(dispatch, winner)['remaining'] == 1, winner)
        require(depart(dispatch, loser)['remaining'] == 0, loser)
        book = close_day(dispatch)
        dispatch.reopen()
        require(call(dispatch, 'GET', '/closures/book') == book, book)
        print(json.dumps({'case': 'crossed_routes', 'winner': winner, 'move': replay, 'book': book['closure_id']}))


def compatible(order):
    with counters() as (dispatch, field):
        sample, cards = open_day(dispatch)
        register_pair(dispatch, sample, cards, 'compatible')
        first, second = (cards[label] for label in order)
        wave = issue_wave(dispatch, field, 'w1', list(cards.values()))
        require(wave['mode'] == 'all' and {step['card_id'] for step in wave['authorized']} == set(cards.values()), wave)
        dispatch.stop()
        early = call(field, 'POST', '/field-moves', move_body('w1', first))
        late = call(field, 'POST', '/field-moves', move_body('w1', second))
        dispatch.start()
        report(dispatch, 'w1', late)
        pending = call(dispatch, 'GET', '/move-waves/w1')
        require(pending['pending_cards'] == [first], pending)
        call(dispatch, 'POST', '/move-waves', {'pair_id': 'pair', 'wave_id': 'w2', 'cards': [first]}, expected=202)
        report(dispatch, 'w1', early)
        issue_wave(dispatch, field, 'w2', [first, second])
        report(dispatch, 'w2', early, expected=409)
        arrived = call(field, 'POST', '/field-moves', move_body('w2', first))
        stayed = call(field, 'POST', '/field-moves', move_body('w2', second, 'stayed'))
        report(dispatch, 'w2', arrived)
        require(depart(dispatch, first)['remaining'] == 1, arrived)
        depart(dispatch, second, expected=202)
        report(dispatch, 'w2', stayed)
        issue_wave(dispatch, field, 'w3', [second])
        report(dispatch, 'w3', call(field, 'POST', '/field-moves', move_body('w3', second)))
        require(depart(dispatch, second)['remaining'] == 0, stayed)
        close_day(dispatch)
        print(json.dumps({'case': 'compatible_routes', 'order': order, 'moves': [early, late], 'stayed': stayed}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--role', choices=('dispatch', 'field'), default='dispatch')
    parser.add_argument('--db', default='guide.sqlite')
    commands = parser.add_subparsers(dest='command', required=True)
    server = commands.add_parser('serve')
    server.add_argument('--host', choices=('127.0.0.1',), default='127.0.0.1')
    server.add_argument('--port', type=int, default=8765)
    commands.add_parser('baseline')
    commands.add_parser('exercise')
    args = parser.parse_args()
    if args.command == 'serve':
        serve(args)
    elif args.command == 'baseline':
        baseline()
    else:
        conflict()
        compatible('AB')
        compatible('BA')


if __name__ == '__main__':
    main()
