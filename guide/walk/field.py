"""Field counter for the narrow-walk release.

The field machine keeps its own database and only needs the complete permit
handed over by the dispatch counter.  After installation it can record the
duty officer's outcomes without any connectivity to dispatch.  In a
``first_move`` wave, the first recorded real move settles the round for the
mover; the still-open teammate is presented with a durable ``excluded``
original on query.
"""
from __future__ import annotations

import json
import sqlite3
from sqlite3 import Connection

from guide.contracts import GuideError, check_fields, identifier


def init_field_schema(db: Connection) -> None:
    db.execute('''CREATE TABLE IF NOT EXISTS field_waves (
        wave_id TEXT PRIMARY KEY NOT NULL,
        pair_id TEXT NOT NULL,
        mode TEXT NOT NULL,
        permit_json TEXT NOT NULL
    )''')
    db.execute('''CREATE TABLE IF NOT EXISTS field_receipts (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        move_id TEXT NOT NULL UNIQUE,
        wave_id TEXT NOT NULL,
        card_id TEXT NOT NULL,
        outcome TEXT NOT NULL,
        receipt_json TEXT NOT NULL,
        UNIQUE (wave_id, card_id)
    )''')


def initialize_field_database(database: str) -> None:
    with sqlite3.connect(database, timeout=5) as db:
        db.execute('PRAGMA foreign_keys = ON')
        init_field_schema(db)


def _load_permit(db: Connection, wave_id: str) -> dict:
    row = db.execute('SELECT permit_json FROM field_waves WHERE wave_id = ?', (wave_id,)).fetchone()
    if row is None:
        raise GuideError(404, 'field_wave_not_found', wave_id=wave_id)
    permit = json.loads(row['permit_json'])
    if not isinstance(permit, dict):
        raise GuideError(400, 'invalid_permit')
    return permit


def _parse_permit(permit) -> dict:
    if isinstance(permit, str):
        try:
            permit = json.loads(permit)
        except (ValueError, TypeError) as error:
            raise GuideError(400, 'invalid_permit') from error
    if not isinstance(permit, dict):
        raise GuideError(400, 'invalid_permit')
    wave_id = permit.get('wave_id')
    pair_id = permit.get('pair_id')
    mode = permit.get('mode')
    authorized = permit.get('authorized')
    if not isinstance(wave_id, str) or not isinstance(pair_id, str):
        raise GuideError(400, 'invalid_permit')
    if mode not in ('all', 'first_move'):
        raise GuideError(400, 'invalid_permit')
    if not isinstance(authorized, list) or not 1 <= len(authorized) <= 2:
        raise GuideError(400, 'invalid_permit')
    for item in authorized:
        if not isinstance(item, dict) or set(item) != {'card_id', 'from', 'to'}:
            raise GuideError(400, 'invalid_permit_authorized')
        identifier(item['card_id'], 'permit.card_id', limit=85)
        identifier(item['from'], 'permit.from')
        identifier(item['to'], 'permit.to')
    identifier(wave_id, 'wave_id')
    identifier(pair_id, 'pair_id')
    return permit


def install_field_wave(db: Connection, body: dict) -> dict:
    check_fields(body, 'permit')
    permit = _parse_permit(body['permit'])
    wave_id = permit['wave_id']
    canonical = json.dumps(permit, ensure_ascii=False, sort_keys=True)
    existing = db.execute('SELECT permit_json FROM field_waves WHERE wave_id = ?',
                          (wave_id,)).fetchone()
    if existing is not None:
        if json.dumps(json.loads(existing['permit_json']), ensure_ascii=False, sort_keys=True) != canonical:
            raise GuideError(409, 'permit_conflict', wave_id=wave_id)
        return {'wave_id': wave_id}
    db.execute('INSERT INTO field_waves(wave_id, pair_id, mode, permit_json) VALUES (?, ?, ?, ?)',
               (wave_id, permit['pair_id'], permit['mode'],
                json.dumps(permit, ensure_ascii=False)))
    return {'wave_id': wave_id}


def _receipt_for(db: Connection, move_id: str) -> dict | None:
    row = db.execute('SELECT receipt_json FROM field_receipts WHERE move_id = ?',
                     (move_id,)).fetchone()
    return json.loads(row['receipt_json']) if row is not None else None


def record_field_move(db: Connection, body: dict) -> dict:
    check_fields(body, 'wave_id', 'move_id', 'card_id', 'outcome')
    wave_id = identifier(body['wave_id'], 'wave_id')
    move_id = identifier(body['move_id'], 'move_id')
    card_id = identifier(body['card_id'], 'card_id', limit=85)
    outcome = body['outcome']
    if outcome not in ('moved', 'stayed') or not isinstance(outcome, str):
        raise GuideError(400, 'invalid_outcome', outcome=outcome)

    permit = _load_permit(db, wave_id)
    step = next((item for item in permit['authorized'] if item['card_id'] == card_id), None)
    if step is None:
        raise GuideError(409, 'card_not_authorized', wave_id=wave_id, card_id=card_id)

    replay = _receipt_for(db, move_id)
    if replay is not None:
        if (replay['wave_id'], replay['card_id'], replay['outcome']) != (wave_id, card_id, outcome):
            raise GuideError(409, 'request_conflict', move_id=move_id)
        return replay

    slot = db.execute('SELECT move_id, receipt_json FROM field_receipts WHERE wave_id = ? AND card_id = ?',
                      (wave_id, card_id)).fetchone()
    if slot is not None:
        raise GuideError(409, 'move_already_recorded', wave_id=wave_id, card_id=card_id,
                         move_id=slot['move_id'])

    if permit['mode'] == 'first_move':
        other_moved = db.execute('''SELECT 1 FROM field_receipts
            WHERE wave_id = ? AND card_id != ? AND outcome = 'moved' LIMIT 1''',
            (wave_id, card_id)).fetchone()
        if other_moved is not None:
            # The first real move already settled the round; this teammate lost
            # first-move eligibility and its excluded original is served by GET.
            raise GuideError(409, 'move_excluded', wave_id=wave_id, card_id=card_id)

    receipt = {
        'pair_id': permit['pair_id'],
        'wave_id': wave_id,
        'card_id': card_id,
        'move_id': move_id,
        'outcome': outcome,
        'from': step['from'],
        'to': step['to'],
    }
    db.execute('''INSERT INTO field_receipts(move_id, wave_id, card_id, outcome, receipt_json)
        VALUES (?, ?, ?, ?, ?)''',
        (move_id, wave_id, card_id, outcome, json.dumps(receipt, ensure_ascii=False)))
    return receipt


def read_field_wave(db: Connection, raw_wave_id: str) -> dict:
    wave_id = identifier(raw_wave_id, 'wave_id')
    permit = _load_permit(db, wave_id)
    reports = [json.loads(row['receipt_json']) for row in db.execute(
        'SELECT receipt_json FROM field_receipts WHERE wave_id = ? ORDER BY seq', (wave_id,))]
    recorded = {row['card_id'] for row in db.execute(
        'SELECT card_id FROM field_receipts WHERE wave_id = ?', (wave_id,))}
    first_move_decided = db.execute('''SELECT 1 FROM field_receipts
        WHERE wave_id = ? AND outcome = 'moved' LIMIT 1''', (wave_id,)).fetchone() is not None
    if permit['mode'] == 'first_move' and first_move_decided:
        for item in permit['authorized']:
            if item['card_id'] in recorded:
                continue
            reports.append({
                'pair_id': permit['pair_id'],
                'wave_id': wave_id,
                'card_id': item['card_id'],
                'move_id': None,
                'outcome': 'excluded',
                'from': item['from'],
                'to': item['to'],
            })
    return {'wave_id': wave_id, 'reports': reports}
