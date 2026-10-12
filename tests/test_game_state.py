from copy import deepcopy
from uuid import uuid4

import pytest
from sqlmodel import Session, create_engine, select

from rpg_characters.core.character import Character, UnsupportedMechanics
from rpg_characters.core.creation import CreationValidationError
from rpg_characters.core.game_state import StateAdapter
from rpg_characters.core.history import Revision, VersionConflict
from rpg_characters.core.state_history import StateHistory, StateEvent
from rpg_characters.core.rules import RulesError
from test_creation_complete import valid_choices
from test_history import principal
from test_progression_history import advance_request

ACTOR = principal(scopes=('characters:read', 'characters:write', 'characters:state'))


@pytest.fixture
def state_store(tmp_path, progression_snapshot):
    engine = create_engine('sqlite:///' + str(tmp_path/'state.sqlite'))
    store = StateHistory(engine)
    char = store.create(ACTOR, valid_choices(progression_snapshot), progression_snapshot,
                        name='A', universe_ref='codex:universe/test')
    yield store, char, progression_snapshot
    engine.dispose()


def request(version, kind, **kwargs):
    return {'expected_version': version, 'operation_id': str(uuid4()), 'kind': kind, **kwargs}


def initialize(store, char, catalog):
    return store.operate(ACTOR, char, request(1, 'initialize'), catalog)


def apply(store, char, catalog, kind, **kwargs):
    current = store.get_state(ACTOR, char, catalog)
    return store.operate(ACTOR, char, request(current['version'], kind, **kwargs), catalog)


def test_damage_temporary_hit_points_and_healing_are_audited(state_store):
    store, char, catalog = state_store
    initial = initialize(store, char, catalog)
    maximum = initial['derived']['hit_points']
    assert initial['state']['hp_current'] == maximum
    apply(store, char, catalog, 'temporary_hp', amount=8)
    assert apply(store, char, catalog, 'temporary_hp', amount=3)['state']['hp_temporary'] == 8
    current = store.get_state(ACTOR, char, catalog)
    damage = request(current['version'], 'damage', amount=10)
    result = store.operate(ACTOR, char, damage, catalog)
    assert result['state']['hp_temporary'] == 0
    assert result['state']['hp_current'] == maximum - 2
    assert store.operate(ACTOR, char, damage, catalog) == result
    assert apply(store, char, catalog, 'heal', amount=100)['state']['hp_current'] == maximum
    assert apply(store, char, catalog, 'damage', amount=100)['state']['hp_current'] == 0
    assert store.operate(ACTOR, char, damage, catalog) == result  # older receipt
    rows = store.list(ACTOR, char)
    assert [row['version'] for row in rows] == list(range(1, 8))
    with Session(store.engine) as session:
        events = session.exec(select(StateEvent).order_by(StateEvent.version)).all()
        assert len(events) == 6
        assert all(event.actor_source == 'player' and event.actor_sub == ACTOR['sub'] and event.created_at for event in events)
    result['state']['hp_current'] = 999
    assert store.get_state(ACTOR, char, catalog)['state']['hp_current'] == 0


def test_conditions_and_inventory_are_atomic(state_store):
    store, char, catalog = state_store
    initialize(store, char, catalog)
    condition = next(ref for ref, entity in catalog['data']['mechanics']['entities'].items()
                     if entity['type'] == 'condition')
    assert condition in apply(store, char, catalog, 'add_condition', ref=condition)['state']['conditions']
    assert apply(store, char, catalog, 'remove_condition', ref=condition)['state']['conditions'] == []
    apply(store, char, catalog, 'add_item', ref='equipment/chain-mail', quantity=1)
    current = apply(store, char, catalog, 'equip', ref='equipment/chain-mail', equipped=True)
    assert any(item['equipped'] for item in current['state']['inventory'])
    apply(store, char, catalog, 'add_item', ref='equipment/leather-armor', quantity=1)
    before = store.get_state(ACTOR, char, catalog)
    for kind, params in [('equip', {'ref': 'equipment/leather-armor', 'equipped': True}),
                         ('remove_item', {'ref': 'equipment/chain-mail', 'quantity': 2}),
                         ('add_condition', {'ref': 'spell/fireball'}),
                         ('add_item', {'ref': 'equipment/holy-symbol#private-secret', 'quantity': 1})]:
        with pytest.raises(ValueError):
            store.operate(ACTOR, char, request(before['version'], kind, **params), catalog)
        assert store.get_state(ACTOR, char, catalog) == before
    result = apply(store, char, catalog, 'remove_item', ref='equipment/chain-mail', quantity=1)
    assert 'equipment/chain-mail' not in [item['ref'] for item in result['state']['inventory']]


@pytest.mark.parametrize('cls,pool,level,count', [('wizard', 'spellcasting', 1, 2), ('warlock', 'pact', 1, 1)])
def test_spellcasting_and_pact_pools_are_separate(state_store, cls, pool, level, count):
    store, _, catalog = state_store
    char = store.create(ACTOR, valid_choices(catalog, cls=cls), catalog, name='Caster', universe_ref='codex:universe/test')
    initialize(store, char, catalog)
    for _ in range(count):
        apply(store, char, catalog, 'spend_slot', pool=pool, level=level)
    before = store.get_state(ACTOR, char, catalog)
    for selected, slot_level in [(pool, level), (pool, 9), ('pact' if pool == 'spellcasting' else 'spellcasting', 1)]:
        with pytest.raises(ValueError):
            store.operate(ACTOR, char, request(before['version'], 'spend_slot', pool=selected, level=slot_level), catalog)
    assert store.get_state(ACTOR, char, catalog) == before


@pytest.mark.parametrize('kind', ['short_rest', 'long_rest', 'spend_resource', 'spend_hit_die', 'exhaustion'])
def test_unstructured_rules_are_refused_without_mutation(state_store, kind):
    store, char, catalog = state_store
    current = initialize(store, char, catalog)
    with pytest.raises(UnsupportedMechanics):
        params = {'spend_resource': {'ref': 'class/fighter/second_wind'},
                  'spend_hit_die': {'die': 10, 'rest_operation_id': str(uuid4())},
                  'exhaustion': {'delta': 1}}.get(kind, {})
        store.operate(ACTOR, char, request(current['version'], kind, **params), catalog)
    assert store.get_state(ACTOR, char, catalog) == current
    assert len(store.list(ACTOR, char)) == 2


def test_authorization_precedes_replay_and_initialize_cannot_reset(state_store):
    store, char, catalog = state_store
    initialize(store, char, catalog)
    damage = request(2, 'damage', amount=1)
    current = store.operate(ACTOR, char, damage, catalog)
    for actor in [principal('user/bob', scopes=ACTOR['scope']), principal(scopes=()),
                  principal('service/table', scopes=ACTOR['scope'], use='service')]:
        with pytest.raises((PermissionError, LookupError)):
            store.operate(actor, char, damage, catalog)
    with pytest.raises(ValueError):
        store.operate(ACTOR, char, request(3, 'initialize'), catalog)
    with pytest.raises(VersionConflict):
        store.operate(ACTOR, char, damage | {'amount': 2}, catalog)
    with pytest.raises(VersionConflict):
        store.operate(ACTOR, char, request(2, 'heal', amount=1), catalog)
    assert store.get_state(ACTOR, char, catalog) == current
    with Session(store.engine) as session:
        row = session.get(Character, char)
        row.campaign_ref = 'campaign/test'
        session.add(row)
        session.commit()
    with pytest.raises(UnsupportedMechanics):
        store.operate(ACTOR, char, damage, catalog)


def test_malformed_request_errors_are_localized_and_do_not_echo_input(state_store):
    store, char, catalog = state_store
    initialize(store, char, catalog)
    for lang in ['en', 'fr']:
        local = deepcopy(catalog)
        local['lang'] = lang
        for extra in [{'amount': True}, {'expected_version': True}, {'source': 'private-secret'}, {'kind': 'private-secret'}]:
            with pytest.raises(CreationValidationError) as error:
                store.operate(ACTOR, char, request(2, 'damage', amount=1) | extra, local)
            assert 'private-secret' not in str(error.value.issues)
            assert error.value.issues[0]['code'] == 'invalid_state_operation'
    assert store.get_state(ACTOR, char, catalog)['version'] == 2


def test_state_replay_rejects_corruption_even_with_a_recomputed_checksum(state_store):
    store, char, catalog = state_store
    initialize(store, char, catalog)
    damage = request(2, 'damage', amount=2)
    store.operate(ACTOR, char, damage, catalog)
    with Session(store.engine) as session:
        revision = session.exec(select(Revision).where(Revision.version == 3)).one()
        corrupt = deepcopy(revision.snapshot)
        corrupt['state']['hp_current'] += 1
        revision.snapshot = corrupt
        revision.snapshot_sha256 = store._digest(corrupt)
        session.add(revision)
        session.commit()
    with pytest.raises(ValueError):
        store.operate(ACTOR, char, damage, catalog)
    with pytest.raises(ValueError):
        store.get_state(ACTOR, char, catalog)


def test_legacy_progression_cannot_discard_live_state(state_store):
    store, char, catalog = state_store
    current = initialize(store, char, catalog)
    with pytest.raises(UnsupportedMechanics):
        store.level_up(ACTOR, char, advance_request(catalog, current, 2), catalog)
    with pytest.raises(UnsupportedMechanics):
        store.rollback(ACTOR, char, {'expected_version': 2, 'operation_id': str(uuid4()), 'target_version': 1}, catalog)
    assert store.get_state(ACTOR, char, catalog) == current


def test_concurrent_damage_has_one_winner(state_store, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    store, char, catalog = state_store
    initialize(store, char, catalog)
    barrier = Barrier(2)
    original = StateAdapter.apply
    def synchronized(self, *args):
        result = original(self, *args)
        barrier.wait(timeout=5)
        return result
    monkeypatch.setattr(StateAdapter, 'apply', synchronized)
    def attempt(_):
        try:
            return store.operate(ACTOR, char, request(2, 'damage', amount=1), catalog)['version']
        except VersionConflict:
            return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, range(2)))
    assert sorted(results, key=str) == [3, 'conflict']
    monkeypatch.setattr(StateAdapter, 'apply', original)
    assert store.get_state(ACTOR, char, catalog)['state']['hp_current'] == store.get_state(ACTOR, char, catalog)['derived']['hit_points'] - 1


def test_journal_failure_rolls_back_the_character_update(state_store, monkeypatch):
    store, char, catalog = state_store
    before = initialize(store, char, catalog)
    def fail(*args, **kwargs):
        raise RuntimeError('Journal unavailable')
    monkeypatch.setattr(store, '_append', fail)
    with pytest.raises(RuntimeError):
        store.operate(ACTOR, char, request(2, 'damage', amount=1), catalog)
    assert store.get_state(ACTOR, char, catalog) == before
    assert len(store.list(ACTOR, char)) == 2
    with Session(store.engine) as session:
        assert len(session.exec(select(StateEvent)).all()) == 1


def test_initialization_required_and_wrong_catalogue_refused(state_store, creation_snapshot):
    store, char, catalog = state_store
    with pytest.raises(ValueError):
        store.operate(ACTOR, char, request(1, 'damage', amount=1), catalog)
    assert store.get_state(ACTOR, char, catalog)['state'] == {}
    with pytest.raises(RulesError):
        store.operate(ACTOR, char, request(1, 'initialize'), creation_snapshot)
    assert len(store.list(ACTOR, char)) == 1


def test_untrained_armor_and_exhaustion_condition_are_refused(state_store):
    store, _, catalog = state_store
    char = store.create(ACTOR, valid_choices(catalog, cls='wizard'), catalog,
                        name='Wizard', universe_ref='codex:universe/test')
    initialize(store, char, catalog)
    apply(store, char, catalog, 'add_item', ref='equipment/chain-mail', quantity=1)
    before = store.get_state(ACTOR, char, catalog)
    with pytest.raises(ValueError):
        store.operate(ACTOR, char, request(3, 'equip', ref='equipment/chain-mail', equipped=True), catalog)
    with pytest.raises(UnsupportedMechanics):
        store.operate(ACTOR, char, request(3, 'add_condition', ref='condition/exhaustion'), catalog)
    assert store.get_state(ACTOR, char, catalog) == before


def test_read_snapshot_remains_consistent_when_a_writer_commits_before_replay(state_store, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, current_thread
    store, char, catalog = state_store
    before = initialize(store, char, catalog)
    loaded, resume = Event(), Event()
    original = store._trusted
    def pause_reader(*args):
        result = original(*args)
        if current_thread().name.startswith('snapshot_reader'):
            loaded.set()
            assert resume.wait(timeout=5)
        return result
    monkeypatch.setattr(store, '_trusted', pause_reader)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='snapshot_reader') as pool:
        future = pool.submit(store.get_state, ACTOR, char, catalog)
        try:
            assert loaded.wait(timeout=5)
            updated = store.operate(ACTOR, char, request(2, 'damage', amount=1), catalog)
        finally:
            resume.set()
        assert future.result(timeout=5) == before
    assert store.get_state(ACTOR, char, catalog) == updated


def test_interleaved_writer_before_replay_yields_version_conflict(state_store, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event, current_thread
    store, char, catalog = state_store
    initialize(store, char, catalog)
    loaded, resume = Event(), Event()
    original = store._trusted
    def pause_writer(*args):
        result = original(*args)
        if current_thread().name.startswith('stale_writer'):
            loaded.set()
            assert resume.wait(timeout=5)
        return result
    monkeypatch.setattr(store, '_trusted', pause_writer)
    operation = request(2, 'damage', amount=1)
    with ThreadPoolExecutor(max_workers=1, thread_name_prefix='stale_writer') as pool:
        future = pool.submit(store.operate, ACTOR, char, operation, catalog)
        try:
            assert loaded.wait(timeout=5)
            updated = store.operate(ACTOR, char, operation, catalog)
        finally:
            resume.set()
        with pytest.raises(VersionConflict):
            future.result(timeout=5)
    assert store.operate(ACTOR, char, operation, catalog) == updated
    assert len(store.list(ACTOR, char)) == 3
