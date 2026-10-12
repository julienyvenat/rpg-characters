from copy import deepcopy
from uuid import uuid4

import pytest
from sqlmodel import Session, create_engine, select

from rpg_characters.core.history import SheetHistory, Revision, VersionConflict
from rpg_characters.core.rules import RulesError
from rpg_characters.core.character import Character
from test_character import sheet


def principal(sub='user/alice', scopes=('characters:read', 'characters:write'), use='user'):
    return {'sub': sub, 'scope': list(scopes), 'token_use': use}


@pytest.fixture
def store(tmp_path):
    engine = create_engine('sqlite:///' + str(tmp_path / 'history.sqlite'))
    yield SheetHistory(engine)
    engine.dispose()


def test_rollback_appends_audited_revision_and_retries_once(store, snapshot):
    actor = principal()
    char = store.import_sheet(actor, sheet(), snapshot, name='A', universe_ref='codex:universe/test')
    request = {'expected_version': 1, 'operation_id': str(uuid4()), 'target_version': 1}
    result = store.rollback(actor, char, request, snapshot)
    assert result['version'] == 2
    assert store.rollback(actor, char, request, snapshot) == result
    rows = store.list(actor, char)
    assert [row['version'] for row in rows] == [1, 2]
    assert rows[1]['actor_sub'] == 'user/alice'
    assert rows[1]['kind'] == 'rollback' and rows[1]['restored_version'] == 1
    assert rows[0]['snapshot'] == rows[1]['snapshot']
    assert rows[1]['created_at']
    assert store.get(actor, char)['derived']['validation']['scope'] == 'derived_values_only'
    with pytest.raises(VersionConflict):
        store.rollback(actor, char, request | {'target_version': 2}, snapshot)
    with pytest.raises(VersionConflict):
        store.rollback(actor, char, request | {'operation_id': str(uuid4())}, snapshot)
    assert len(store.list(actor, char)) == 2


def test_authorization_precedes_replay_and_history(store, snapshot):
    char = store.import_sheet(principal(), sheet(), snapshot, name='A', universe_ref='codex:universe/test')
    request = {'expected_version': 1, 'operation_id': str(uuid4()), 'target_version': 1}
    store.rollback(principal(), char, request, snapshot)
    for actor in (principal('user/bob'), principal('user/admin'), principal('service/table', use='service'), principal(scopes=())):
        with pytest.raises((PermissionError, LookupError)):
            store.rollback(actor, char, request, snapshot)
        with pytest.raises((PermissionError, LookupError)):
            store.list(actor, char)
    assert store.list(principal(), char, limit=1, offset=1)[0]['version'] == 2
    for args in ({'limit': True}, {'limit': 201}, {'offset': -1}):
        with pytest.raises(ValueError):
            store.list(principal(), char, **args)


def test_failed_revision_validation_is_atomic(store, snapshot):
    char = store.import_sheet(principal(), sheet(), snapshot, name='A', universe_ref='codex:universe/test')
    request = {'expected_version': 1, 'operation_id': str(uuid4()), 'target_version': 1}
    with Session(store.engine) as session:
        row = session.exec(select(Revision)).one()
        source = deepcopy(row.snapshot)
        source['data']['level'] = True
        row.snapshot = source
        row.snapshot_sha256 = store._digest(source)
        session.add(row)
        session.commit()
    with pytest.raises(ValueError):
        store.rollback(principal(), char, request, snapshot)
    assert store.get(principal(), char)['version'] == 1
    assert len(store.list(principal(), char)) == 1
    with pytest.raises(ValueError):
        store.rollback(principal(), char, request | {'expected_version': True}, snapshot)
    with pytest.raises(ValueError):
        store.rollback(principal(), char, request | {'operation_id': 'not-an-operation'}, snapshot)


def test_provenance_and_no_revision_aliases(store, snapshot, creation_snapshot):
    char = store.import_sheet(principal(), sheet(), snapshot, name='A', universe_ref='codex:universe/test')
    first = store.list(principal(), char)[0]
    first['snapshot']['data']['level'] = 20
    assert store.list(principal(), char)[0]['snapshot']['data']['level'] == 1
    request = {'expected_version': 1, 'operation_id': str(uuid4()), 'target_version': 1}
    with pytest.raises(RulesError):
        store.rollback(principal(), char, request, creation_snapshot)
    assert store.get(principal(), char)['version'] == 1
    with Session(store.engine) as session:
        record = session.get(Character, char)
        record.campaign_ref = 'campaign/test'
        session.add(record)
        session.commit()
    with pytest.raises(ValueError):
        store.list(principal(), char)


def test_concurrent_rollback_has_one_winner(store, snapshot, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from rpg_characters.core.character import DndAdapter
    char = store.import_sheet(principal(), sheet(), snapshot, name='A', universe_ref='codex:universe/test')
    barrier = Barrier(2)
    compute = DndAdapter.compute

    def synchronized(self, value, catalog):
        result = compute(self, value, catalog)
        barrier.wait(timeout=5)
        return result

    monkeypatch.setattr(DndAdapter, 'compute', synchronized)

    def attempt():
        try:
            return store.rollback(principal(), char, {'expected_version': 1,
                                  'operation_id': str(uuid4()), 'target_version': 1}, snapshot)['version']
        except VersionConflict:
            return 'conflict'

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(lambda _: attempt(), range(2)))
    assert sorted(outcomes, key=str) == [2, 'conflict']
    assert store.get(principal(), char)['version'] == 2
    assert len(store.list(principal(), char)) == 2


def test_french_catalogue_import_and_rollback(store, snapshot):
    french = deepcopy(snapshot)
    french['lang'] = 'fr'
    char = store.import_sheet(principal(), sheet(), french, name='A', universe_ref='codex:universe/test')
    result = store.rollback(principal(), char, {'expected_version': 1,
                            'operation_id': str(uuid4()), 'target_version': 1}, french)
    assert result['version'] == 2


def test_corrupt_replay_is_refused(store, snapshot):
    char = store.import_sheet(principal(), sheet(), snapshot, name='A', universe_ref='codex:universe/test')
    request = {'expected_version': 1, 'operation_id': str(uuid4()), 'target_version': 1}
    store.rollback(principal(), char, request, snapshot)
    with Session(store.engine) as session:
        row = session.exec(select(Revision).where(Revision.version == 2)).one()
        source = deepcopy(row.snapshot)
        source['derived']['hp_max'] = -5
        row.snapshot = source
        session.add(row)
        session.commit()
    with pytest.raises(ValueError):
        store.rollback(principal(), char, request, snapshot)
    assert store.get(principal(), char)['version'] == 2
