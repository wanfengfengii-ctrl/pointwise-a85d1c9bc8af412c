"""Dispatch counter for the narrow-walk dual-team release.

Owns the pair registration, signed wave issuances and the verified field
originals (reports).  The dispatch database is independent of the field
counter's database; materials cross only through the JSON HTTP handover.
"""
from __future__ import annotations

import json
import os
from sqlite3 import Connection

from guide.admit.cards import read_card
from guide.admit.sessions import find_session
from guide.contracts import GuideError, check_fields, identifier
from guide.route.maps import read_map
from guide.route.releases import read_release
from guide.walk.planner import TeamPlan, next_step, plan_wave

# The whole venue publishes exactly one conflict convention.  Deployments may
# pin it with NARROW_WALK_POLICY; the documented contract accepts either.
POLICY = os.environ.get('NARROW_WALK_POLICY', 'dispatch').strip().lower()
if POLICY not in ('dispatch', 'field'):
    POLICY = 'dispatch'

_OUTCOMES = ('moved', 'stayed', 'excluded')
_REPORT_KEYS = {'pair_id', 'wave_id', 'card_id', 'move_id', 'outcome', 'from', 'to'}


def init_walk_schema(db: Connection) -> None:
    db.execute('''CREATE TABLE IF NOT EXISTS walk_pairs (
        pair_id TEXT PRIMARY KEY NOT NULL,
        session_id TEXT NOT NULL UNIQUE REFERENCES sessions(session_id),
        payload TEXT NOT NULL
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS walk_waves (
        created_seq INTEGER PRIMARY KEY AUTOINCREMENT,
        wave_id TEXT NOT NULL UNIQUE,
        pair_id TEXT NOT NULL REFERENCES walk_pairs(pair_id),
        cards_json TEXT NOT NULL,
        payload TEXT NOT NULL
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS walk_terminals (
        wave_id TEXT NOT NULL REFERENCES walk_waves(wave_id),
        card_id TEXT NOT NULL,
        outcome TEXT NOT NULL,
        move_id TEXT,
        step_from TEXT NOT NULL,
        step_to TEXT NOT NULL,
        report_json TEXT NOT NULL,
        PRIMARY KEY (wave_id, card_id)
    )''')
    db.execute('CREATE INDEX IF NOT EXISTS walk_terminals_card ON walk_terminals(card_id)')


# ---------------------------------------------------------------------------
# Pair registration
# ---------------------------------------------------------------------------

def _load_pair_row(db: Connection, pair_id: str):
    row = db.execute('SELECT payload FROM walk_pairs WHERE pair_id = ?', (pair_id,)).fetchone()
    return json.loads(row['payload']) if row is not None else None


def _validate_route(db: Connection, session, card, route, physical) -> tuple[str, ...]:
    if not isinstance(route, list) or len(route) < 2:
        raise GuideError(400, 'invalid_route', card_id=card.card_id)
    nodes = tuple(identifier(node, 'route.node') for node in route)
    if len(set(nodes)) != len(nodes):
        raise GuideError(409, 'route_repeated_stop', card_id=card.card_id, route=list(nodes))
    if nodes[0] not in physical.starts:
        raise GuideError(409, 'route_bad_start', card_id=card.card_id,
                         start=nodes[0], starts=list(physical.starts))
    if nodes[-1] not in physical.halls:
        raise GuideError(409, 'route_not_to_hall', card_id=card.card_id, hall=nodes[-1],
                         halls=list(physical.halls))
    if nodes[-1] != card.hall:
        raise GuideError(409, 'route_hall_mismatch', card_id=card.card_id,
                         route_hall=nodes[-1], committed_hall=card.hall)
    links = set(physical.links)
    for index, (source, target) in enumerate(zip(nodes, nodes[1:])):
        if (source, target) not in links:
            raise GuideError(409, 'route_invalid_link', card_id=card.card_id, index=index,
                             source=source, target=target)
    return nodes


def register_walk_pair(db: Connection, body: dict) -> dict:
    check_fields(body, 'session_id', 'pair_id', 'teams')
    session_id = identifier(body['session_id'], 'session_id')
    pair_id = identifier(body['pair_id'], 'pair_id')
    raw_teams = body['teams']
    if not isinstance(raw_teams, list) or len(raw_teams) != 2:
        raise GuideError(400, 'invalid_teams', field='teams')
    teams = []
    card_ids = []
    for item in raw_teams:
        if not isinstance(item, dict) or set(item) != {'card_id', 'route'}:
            raise GuideError(400, 'invalid_team', field='teams')
        card_id = identifier(item['card_id'], 'card_id', limit=85)
        route = item['route']
        teams.append({'card_id': card_id, 'route': route})
        card_ids.append(card_id)
    if len(set(card_ids)) != 2:
        raise GuideError(400, 'duplicate_team_card', field='teams')

    existing = _load_pair_row(db, pair_id)
    if existing is not None:
        if existing['session_id'] != session_id or existing['teams'] != teams:
            raise GuideError(409, 'request_conflict', pair_id=pair_id)
        return existing

    session = find_session(db, session_id)
    if session is None:
        raise GuideError(404, 'session_not_found', session_id=session_id)
    if session.status == 'closed':
        raise GuideError(409, 'session_closed', session_id=session_id)

    cards = []
    for team in teams:
        try:
            card = read_card(db, team['card_id'])
        except GuideError as error:
            if error.status == 404:
                raise GuideError(404, 'card_not_found', card_id=team['card_id']) from error
            raise
        if card.session_id != session_id:
            raise GuideError(409, 'foreign_card', card_id=card.card_id, session_id=session_id)
        cards.append(card)

    other_pair = db.execute('SELECT pair_id FROM walk_pairs WHERE session_id = ?',
                           (session_id,)).fetchone()
    if other_pair is not None:
        raise GuideError(409, 'session_pair_exists', session_id=session_id,
                         pair_id=other_pair['pair_id'])

    release = read_release(db, session.release_id)
    physical = read_map(db, release.map_id)
    validated = []
    starts = []
    for team, card in zip(teams, cards):
        nodes = _validate_route(db, session, card, team['route'], physical)
        validated.append({'card_id': team['card_id'], 'route': list(nodes)})
        starts.append(nodes[0])
    if starts[0] == starts[1]:
        raise GuideError(409, 'same_route_start', starts=starts)

    positions = {team['card_id']: team['route'][0] for team in validated}
    record = {
        'session_id': session_id,
        'pair_id': pair_id,
        'teams': validated,
        'positions': positions,
    }
    db.execute('INSERT INTO walk_pairs(pair_id, session_id, payload) VALUES (?, ?, ?)',
               (pair_id, session_id, json.dumps(record, ensure_ascii=False)))
    return record


def read_walk_pair(db: Connection, pair_id: str) -> dict:
    pair_id = identifier(pair_id, 'pair_id')
    record = _load_pair_row(db, pair_id)
    if record is None:
        raise GuideError(404, 'pair_not_found', pair_id=pair_id)
    return record


# ---------------------------------------------------------------------------
# Wave issuance
# ---------------------------------------------------------------------------

def _pair_teams(record: dict) -> tuple[TeamPlan, ...]:
    return tuple(TeamPlan(card_id=team['card_id'], route=tuple(team['route']))
                 for team in record['teams'])


def _moved_counts(db: Connection, pair_id: str) -> dict[str, int]:
    rows = db.execute('''SELECT t.card_id AS card_id, COUNT(*) AS moves
        FROM walk_terminals AS t JOIN walk_waves AS w USING (wave_id)
        WHERE w.pair_id = ? AND t.outcome = 'moved'
        GROUP BY t.card_id''', (pair_id,)).fetchall()
    return {row['card_id']: row['moves'] for row in rows}


def _wave_row(db: Connection, wave_id: str):
    row = db.execute('SELECT * FROM walk_waves WHERE wave_id = ?', (wave_id,)).fetchone()
    if row is None:
        return None
    return row, json.loads(row['payload'])


def _pending_for_wave(db: Connection, wave_payload: dict) -> list[str]:
    done = {row['card_id'] for row in db.execute(
        'SELECT card_id FROM walk_terminals WHERE wave_id = ?', (wave_payload['wave_id'],))}
    return [item['card_id'] for item in wave_payload['authorized'] if item['card_id'] not in done]


def _assert_all_waves_settled(db: Connection, pair_id: str) -> None:
    rows = db.execute('SELECT payload FROM walk_waves WHERE pair_id = ? ORDER BY created_seq',
                      (pair_id,)).fetchall()
    for row in rows:
        payload = json.loads(row['payload'])
        pending = _pending_for_wave(db, payload)
        if pending:
            raise GuideError(202, 'wave_terminals_pending', pair_id=pair_id,
                             wave_id=payload['wave_id'], pending_cards=pending)


def issue_move_wave(db: Connection, body: dict) -> dict:
    check_fields(body, 'pair_id', 'wave_id', 'cards')
    pair_id = identifier(body['pair_id'], 'pair_id')
    wave_id = identifier(body['wave_id'], 'wave_id')
    raw_cards = body['cards']
    if not isinstance(raw_cards, list) or not 1 <= len(raw_cards) <= 2:
        raise GuideError(400, 'invalid_cards', field='cards')
    requested_cards = []
    for card_id in raw_cards:
        if not isinstance(card_id, str):
            raise GuideError(400, 'invalid_card', field='cards')
        requested_cards.append(identifier(card_id, 'cards.card_id', limit=85))
    if len(set(requested_cards)) != len(requested_cards):
        raise GuideError(400, 'duplicate_card_in_wave', field='cards')

    pair = _load_pair_row(db, pair_id)
    if pair is None:
        raise GuideError(404, 'pair_not_found', pair_id=pair_id)

    existing = db.execute('SELECT cards_json, payload FROM walk_waves WHERE wave_id = ?',
                         (wave_id,)).fetchone()
    if existing is not None:
        if json.loads(existing['cards_json']) != requested_cards or \
                json.loads(existing['payload'])['pair_id'] != pair_id:
            raise GuideError(409, 'request_conflict', wave_id=wave_id)
        return json.loads(existing['payload'])

    _assert_all_waves_settled(db, pair_id)

    base_teams = _pair_teams(pair)
    index_by_card = {team.card_id: index for index, team in enumerate(base_teams)}
    requested_indices = []
    for card_id in requested_cards:
        if card_id not in index_by_card:
            raise GuideError(409, 'card_not_in_pair', pair_id=pair_id, card_id=card_id)
        requested_indices.append(index_by_card[card_id])

    moves = _moved_counts(db, pair_id)
    teams = tuple(TeamPlan(team.card_id, team.route, moves.get(team.card_id, 0))
                  for team in base_teams)
    # Halls are the map halls; the route's final node is the committed hall.
    session = find_session(db, pair['session_id'])
    release = read_release(db, session.release_id)
    physical = read_map(db, release.map_id)
    halls = frozenset(physical.halls)

    decision = plan_wave(teams, halls, tuple(requested_indices), POLICY)
    if decision is None:
        raise GuideError(409, 'no_feasible_move', pair_id=pair_id, wave_id=wave_id,
                         cards=requested_cards)

    authorized = []
    for team_index in decision.authorized:
        step = next_step(teams[team_index])
        if step is None:
            raise GuideError(409, 'step_unavailable', card_id=teams[team_index].card_id)
        authorized.append({'card_id': teams[team_index].card_id, 'from': step[0], 'to': step[1]})

    response = {
        'pair_id': pair_id,
        'wave_id': wave_id,
        'policy': POLICY,
        'mode': decision.mode,
        'authorized': authorized,
        'permit': {
            'kind': 'narrow-walk-permit',
            'version': 1,
            'pair_id': pair_id,
            'wave_id': wave_id,
            'policy': POLICY,
            'mode': decision.mode,
            'authorized': authorized,
        },
    }
    db.execute('''INSERT INTO walk_waves(wave_id, pair_id, cards_json, payload)
        VALUES (?, ?, ?, ?)''',
        (wave_id, pair_id, json.dumps(requested_cards, ensure_ascii=False),
         json.dumps(response, ensure_ascii=False)))
    return response


def read_move_wave(db: Connection, wave_id: str) -> dict:
    wave_id = identifier(wave_id, 'wave_id')
    found = _wave_row(db, wave_id)
    if found is None:
        raise GuideError(404, 'move_wave_not_found', wave_id=wave_id)
    _, payload = found
    reports = [json.loads(row['report_json']) for row in db.execute(
        'SELECT report_json FROM walk_terminals WHERE wave_id = ? ORDER BY rowid', (wave_id,))]
    return {
        'pair_id': payload['pair_id'],
        'wave_id': payload['wave_id'],
        'policy': payload['policy'],
        'mode': payload['mode'],
        'authorized': payload['authorized'],
        'reports': reports,
        'pending_cards': _pending_for_wave(db, payload),
    }


# ---------------------------------------------------------------------------
# Verified field originals
# ---------------------------------------------------------------------------

def accept_move_report(db: Connection, body: dict) -> dict:
    check_fields(body, 'wave_id', 'report')
    wave_id = identifier(body['wave_id'], 'wave_id')
    report = body['report']
    if not isinstance(report, dict) or set(report) != _REPORT_KEYS:
        raise GuideError(400, 'invalid_report')
    report_wave = report['wave_id']
    if not isinstance(report_wave, str):
        raise GuideError(400, 'invalid_report')
    report_wave = identifier(report_wave, 'report.wave_id')
    report_pair = identifier(report['pair_id'], 'report.pair_id')
    card_id = identifier(report['card_id'], 'report.card_id', limit=85)
    outcome = report['outcome']
    if outcome not in _OUTCOMES or not isinstance(outcome, str):
        raise GuideError(400, 'invalid_report_outcome', outcome=outcome)
    move_id = report['move_id']
    if move_id is not None:
        move_id = identifier(move_id, 'report.move_id')
    step_from = identifier(report['from'], 'report.from')
    step_to = identifier(report['to'], 'report.to')

    found = _wave_row(db, wave_id)
    if found is None:
        raise GuideError(404, 'move_wave_not_found', wave_id=wave_id)
    _, wave = found
    if report_wave != wave_id or report_pair != wave['pair_id']:
        raise GuideError(409, 'report_cross_wave', wave_id=wave_id,
                         report_wave=report_wave, report_pair=report_pair)

    authorized = {item['card_id']: item for item in wave['authorized']}
    if card_id not in authorized:
        raise GuideError(409, 'report_unauthorized_card', wave_id=wave_id, card_id=card_id)
    expected_step = authorized[card_id]
    if (step_from, step_to) != (expected_step['from'], expected_step['to']):
        raise GuideError(409, 'report_step_mismatch', wave_id=wave_id, card_id=card_id,
                         expected=[expected_step['from'], expected_step['to']],
                         actual=[step_from, step_to])
    if outcome == 'excluded' and wave['mode'] != 'first_move':
        raise GuideError(409, 'excluded_without_first_move', wave_id=wave_id, card_id=card_id)

    existing = db.execute('SELECT report_json FROM walk_terminals WHERE wave_id = ? AND card_id = ?',
                          (wave_id, card_id)).fetchone()
    canonical = {'pair_id': report_pair, 'wave_id': wave_id, 'card_id': card_id,
                 'move_id': move_id, 'outcome': outcome, 'from': step_from, 'to': step_to}
    if existing is not None:
        stored = json.loads(existing['report_json'])
        if stored != canonical:
            raise GuideError(409, 'terminal_already_recorded', wave_id=wave_id, card_id=card_id)
        return {'report': stored}

    # Position progress must match the step issued for this round.  Earlier
    # waves of the pair are already fully settled before this wave was issued.
    pair = _load_pair_row(db, wave['pair_id'])
    team = next(item for item in pair['teams'] if item['card_id'] == card_id)
    prior_moves = db.execute('''SELECT COUNT(*) AS n FROM walk_terminals AS t
        JOIN walk_waves AS w USING (wave_id)
        WHERE w.pair_id = ? AND t.card_id = ? AND t.outcome = 'moved'
          AND t.wave_id != ?''', (wave['pair_id'], card_id, wave_id)).fetchone()['n']
    route = tuple(team['route'])
    if prior_moves >= len(route) - 1 or (route[prior_moves], route[prior_moves + 1]) != (step_from, step_to):
        raise GuideError(409, 'report_step_position_mismatch', wave_id=wave_id, card_id=card_id)

    db.execute('''INSERT INTO walk_terminals(wave_id, card_id, outcome, move_id, step_from, step_to,
        report_json) VALUES (?, ?, ?, ?, ?, ?, ?)''',
        (wave_id, card_id, outcome, move_id, step_from, step_to,
         json.dumps(canonical, ensure_ascii=False)))
    return {'report': canonical}


# ---------------------------------------------------------------------------
# Exit gate: participating cards may only leave after hall arrival verified
# ---------------------------------------------------------------------------

def participating_pair(db: Connection, session_id: str, card_id: str) -> dict | None:
    row = db.execute('SELECT payload FROM walk_pairs WHERE session_id = ?',
                     (session_id,)).fetchone()
    if row is None:
        return None
    pair = json.loads(row['payload'])
    if not any(team['card_id'] == card_id for team in pair['teams']):
        return None
    return pair


def require_participant_arrival(db: Connection, session_id: str, card_id: str) -> None:
    pair = participating_pair(db, session_id, card_id)
    if pair is None:
        return
    team = next(team for team in pair['teams'] if team['card_id'] == card_id)
    hall = team['route'][-1]
    arrived = db.execute('''SELECT 1 FROM walk_terminals AS t
        JOIN walk_waves AS w USING (wave_id)
        WHERE w.pair_id = ? AND t.card_id = ? AND t.outcome = 'moved' AND t.step_to = ?
        LIMIT 1''', (pair['pair_id'], card_id, hall)).fetchone()
    if arrived is None:
        raise GuideError(202, 'walk_arrival_pending', session_id=session_id,
                        pair_id=pair['pair_id'], card_id=card_id, promised_hall=hall)
