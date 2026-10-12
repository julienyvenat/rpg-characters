from copy import deepcopy
from uuid import uuid4

import pytest
from sqlmodel import Session, create_engine, select

from rpg_characters.core.character import UnsupportedMechanics
from rpg_characters.core.creation import CreationValidationError
from rpg_characters.core.state_history import StateHistory, StateEvidence, CompletedRest
from rpg_characters.core.mechanics import GAME_VERSION, GAME_SHA256
from test_creation_complete import valid_choices
from test_game_state import ACTOR, request, apply
from test_progression_history import advance_request


@pytest.fixture
def game_store(tmp_path, game_snapshot):
    engine = create_engine('sqlite:///' + str(tmp_path/'recovery.sqlite'))
    store = StateHistory(engine)
    char = store.create(ACTOR, valid_choices(game_snapshot), game_snapshot,
                        name='Game', universe_ref='codex:universe/test')
    store.operate(ACTOR, char, request(1, 'initialize'), game_snapshot)
    yield store, char, game_snapshot
    engine.dispose()


def context(kind, initial_hp, start=0, **changes):
    duration = 3600 if kind == 'short_rest' else 28800
    return {'rest_id': str(uuid4()), 'started_at': start, 'ended_at': start + duration,
            'initial_hp': initial_hp, 'sleep_seconds': 0 if kind == 'short_rest' else 21600,
            'light_activity_seconds': 3600 if kind == 'short_rest' else 7200,
            'interruptions': [], 'resumed': False, **changes}


def rest(store, char, catalog, kind, evidence):
    current = store.get_state(ACTOR, char, catalog)
    operation = request(current['version'], kind)
    return store.operate(ACTOR, char, operation, catalog, server_context=evidence), operation


def test_resources_short_rest_and_server_dice_are_persisted_once(game_store, monkeypatch):
    store, char, catalog = game_store
    current = store.get_state(ACTOR, char, catalog)
    assert current['adapter_version'] == GAME_VERSION
    assert current['mechanics_sha256'] == GAME_SHA256
    key = 'class/fighter/second_wind'
    maximum = current['state']['class_resources'][key]
    apply(store, char, catalog, 'spend_resource', ref=key)
    damaged = apply(store, char, catalog, 'damage', amount=5)
    rested, operation = rest(store, char, catalog, 'short_rest', context('short_rest', damaged['state']['hp_current']))
    assert rested['state']['class_resources'][key] == maximum
    assert rested['state']['hp_current'] == damaged['state']['hp_current']
    assert store.operate(ACTOR, char, operation, catalog) == rested  # replay needs no fresh proof
    monkeypatch.setattr('rpg_characters.core.state_history.secrets.randbelow', lambda faces: 0)
    current = store.get_state(ACTOR, char, catalog)
    spend = request(current['version'], 'spend_hit_die', die=10, rest_operation_id=operation['operation_id'])
    healed = store.operate(ACTOR, char, spend, catalog)
    assert healed['state']['hp_current'] == damaged['state']['hp_current'] + 2  # 1 + Con12 modifier
    assert healed['state']['hit_dice'] == {'10': 0}
    monkeypatch.setattr('rpg_characters.core.state_history.secrets.randbelow', lambda _: (_ for _ in ()).throw(AssertionError('rerolled')))
    assert store.operate(ACTOR, char, spend, catalog) == healed
    with Session(store.engine) as session:
        evidence = session.exec(select(StateEvidence).where(StateEvidence.operation_id == spend['operation_id'])).one()
        assert evidence.payload['server_roll'] == 1
    assert store.get_state(ACTOR, char, catalog) == healed


def test_long_rest_recovers_all_pools_and_reduces_exhaustion(game_store):
    store, char, catalog = game_store
    apply(store, char, catalog, 'damage', amount=3)
    apply(store, char, catalog, 'temporary_hp', amount=5)
    apply(store, char, catalog, 'exhaustion', delta=2)
    apply(store, char, catalog, 'spend_resource', ref='class/fighter/second_wind')
    before = store.get_state(ACTOR, char, catalog)
    rested, operation = rest(store, char, catalog, 'long_rest', context('long_rest', before['state']['hp_current']))
    assert rested['state']['hp_current'] == rested['derived']['hit_points']
    assert rested['state']['hp_temporary'] == 0
    assert rested['state']['hit_dice'] == rested['derived']['hit_dice']
    assert rested['state']['exhaustion'] == 1
    assert rested['state']['class_resources']['class/fighter/second_wind'] == 2
    assert store.operate(ACTOR, char, operation, catalog) == rested
    with Session(store.engine) as session:
        assert len(session.exec(select(CompletedRest)).all()) == 1
    too_soon = context('long_rest', rested['state']['hp_current'], start=28800)
    with pytest.raises(ValueError):
        rest(store, char, catalog, 'long_rest', too_soon)
    assert store.get_state(ACTOR, char, catalog) == rested
    later, _ = rest(store, char, catalog, 'long_rest', context('long_rest', rested['state']['hp_current'], start=86400))
    assert later['state']['exhaustion'] == 0


@pytest.mark.parametrize('changes', [
    {'ended_at': 100}, {'initial_hp': 0}, {'interruptions': ['damage']},
    {'previous_long_rest_end': 0}, {'already_completed': False}, {'resumed': True},
    {'ended_at': float('nan')}, {'started_at': True}, {'rest_id': 'private-secret'},
])
def test_invalid_or_player_rest_context_cannot_mutate(game_store, changes):
    store, char, catalog = game_store
    before = store.get_state(ACTOR, char, catalog)
    proof = context('short_rest', before['state']['hp_current'])
    proof.update(changes)
    with pytest.raises((ValueError, UnsupportedMechanics, CreationValidationError)):
        rest(store, char, catalog, 'short_rest', proof)
    assert store.get_state(ACTOR, char, catalog) == before
    with pytest.raises(CreationValidationError):
        store.operate(ACTOR, char, request(2, 'short_rest', server_context=proof), catalog)


def test_rest_context_is_required_and_same_time_cannot_recharge_twice(game_store):
    store, char, catalog = game_store
    before = store.get_state(ACTOR, char, catalog)
    with pytest.raises(UnsupportedMechanics):
        store.operate(ACTOR, char, request(2, 'short_rest'), catalog)
    proof = context('short_rest', before['state']['hp_current'])
    rested, _ = rest(store, char, catalog, 'short_rest', proof)
    for candidate in [proof, context('short_rest', rested['state']['hp_current'])]:
        with pytest.raises(ValueError):
            rest(store, char, catalog, 'short_rest', candidate)
    assert store.get_state(ACTOR, char, catalog) == rested


def test_hit_dice_require_the_rest_and_cannot_heal_new_damage_later(game_store):
    store, char, catalog = game_store
    with pytest.raises(ValueError):
        apply(store, char, catalog, 'spend_hit_die', die=10, rest_operation_id=str(uuid4()))
    current = store.get_state(ACTOR, char, catalog)
    _, operation = rest(store, char, catalog, 'short_rest', context('short_rest', current['state']['hp_current']))
    damaged = apply(store, char, catalog, 'damage', amount=1)
    with pytest.raises(ValueError):
        apply(store, char, catalog, 'spend_hit_die', die=10, rest_operation_id=operation['operation_id'])
    assert store.get_state(ACTOR, char, catalog) == damaged


def test_resource_deficits_survive_level_changes_and_rollback(game_store):
    store, char, catalog = game_store
    spent = apply(store, char, catalog, 'spend_resource', ref='class/fighter/second_wind')
    advanced = store.level_up(ACTOR, char, advance_request(catalog, spent, 2), catalog)
    assert advanced['state']['class_resources']['class/fighter/second_wind'] == 1
    assert advanced['state']['class_resources']['class/fighter/action_surge'] == 1
    with pytest.raises(UnsupportedMechanics):
        apply(store, char, catalog, 'spend_resource', ref='class/fighter/action_surge')
    restored = store.rollback(ACTOR, char, {'expected_version': advanced['version'],
                              'operation_id': str(uuid4()), 'target_version': 1}, catalog)
    assert restored['state']['class_resources'] == {'class/fighter/second_wind': 1}
    assert store.get_state(ACTOR, char, catalog) == restored


def test_exhaustion_death_cannot_be_undone_by_healing_or_rest(game_store):
    store, char, catalog = game_store
    dead = apply(store, char, catalog, 'exhaustion', delta=6)
    assert dead['state']['hp_current'] == 0
    for kind, params in [('heal', {'amount': 1}), ('exhaustion', {'delta': -1})]:
        with pytest.raises(UnsupportedMechanics):
            apply(store, char, catalog, kind, **params)
    with pytest.raises(UnsupportedMechanics):
        rest(store, char, catalog, 'long_rest', context('long_rest', 1))
    assert store.get_state(ACTOR, char, catalog) == dead


def test_resource_unknown_and_wrong_cost_are_refused(game_store):
    store, char, catalog = game_store
    before = store.get_state(ACTOR, char, catalog)
    for ref, amount in [('class/fighter/private-secret', 1), ('class/fighter/second_wind', 2),
                        ('class/fighter/second_wind', True)]:
        with pytest.raises(ValueError):
            apply(store, char, catalog, 'spend_resource', ref=ref, amount=amount)
    assert store.get_state(ACTOR, char, catalog) == before


def test_campaign_player_gm_agent_sources_and_revocation_before_replay(game_store):
    from rpg_characters.core.character import Character
    from rpg_characters.core.state_history import StateEvent
    from test_history import principal
    store, char, catalog = game_store
    actors = {ACTOR['sub']: 'player', 'user/gm': 'human_gm', 'service/table': 'agent'}
    calls = []
    def authorize(actor, character, scope):
        calls.append((actor['sub'], character.campaign_ref, scope))
        return actors.get(actor['sub'])
    with Session(store.engine) as session:
        character = session.get(Character, char)
        character.campaign_ref = 'campaign/test'
        session.add(character)
        session.commit()
    store.state_authorizer = authorize
    gm = principal('user/gm', scopes=ACTOR['scope'])
    agent = principal('service/table', scopes=ACTOR['scope'], use='service')
    before = store.get_state(ACTOR, char, catalog)
    damage = request(before['version'], 'damage', amount=1)
    current = store.operate(gm, char, damage, catalog)
    assert store.operate(gm, char, damage, catalog) == current
    from rpg_characters.core.history import VersionConflict
    with pytest.raises(VersionConflict):
        store.operate(ACTOR, char, damage, catalog)
    healed = store.operate(agent, char, request(current['version'], 'heal', amount=1), catalog)
    assert store.get_state(gm, char, catalog) == healed
    for actor in [gm, agent]:
        with pytest.raises(PermissionError):
            store.operate(actor, char, request(healed['version'], 'add_item', ref='equipment/shield', quantity=1), catalog)
    actors.pop(gm['sub'])
    with pytest.raises(LookupError):
        store.operate(gm, char, damage, catalog)
    with Session(store.engine) as session:
        events = session.exec(select(StateEvent).order_by(StateEvent.version)).all()
        assert [event.actor_source for event in events] == ['player', 'human_gm', 'agent']
    assert sum(actor == gm['sub'] for actor, _, _ in calls) >= 4


def test_action_surge_requires_server_action_and_cannot_repeat_the_turn(game_store):
    store, char, catalog = game_store
    before = store.get_state(ACTOR, char, catalog)
    advanced = store.level_up(ACTOR, char, advance_request(catalog, before, 2), catalog)
    usage = request(advanced['version'], 'spend_resource', ref='class/fighter/action_surge')
    turn = {'turn_ref': 'turn/' + str(uuid4()), 'action_type': 'other', 'spell_ref': None}
    with pytest.raises(UnsupportedMechanics):
        store.operate(ACTOR, char, usage, catalog)
    with pytest.raises((ValueError, UnsupportedMechanics)):
        store.operate(ACTOR, char, usage, catalog, server_context=turn | {'action_type': 'magic'})
    used = store.operate(ACTOR, char, usage, catalog, server_context=turn)
    assert used['state']['class_resources']['class/fighter/action_surge'] == 0
    assert store.operate(ACTOR, char, usage, catalog) == used
    rested, _ = rest(store, char, catalog, 'short_rest', context('short_rest', used['state']['hp_current']))
    assert rested['state']['class_resources']['class/fighter/action_surge'] == 1
    with pytest.raises(ValueError):
        store.operate(ACTOR, char, request(rested['version'], 'spend_resource', ref='class/fighter/action_surge'), catalog, server_context=turn)
    assert store.get_state(ACTOR, char, catalog) == rested


def test_live_progression_preserves_damage_and_current_inventory(game_store):
    store, char, catalog = game_store
    damaged = apply(store, char, catalog, 'damage', amount=2)
    advance = advance_request(catalog, damaged, 2)
    advanced = store.level_up(ACTOR, char, advance, catalog)
    assert advanced['state']['hp_current'] == advanced['derived']['hit_points'] - 2
    assert advanced['state']['hit_dice'] == {'10': 2}
    assert store.level_up(ACTOR, char, advance, catalog) == advanced
    equipped = apply(store, char, catalog, 'add_item', ref='equipment/shield', quantity=1)
    rollback = {'expected_version': equipped['version'], 'operation_id': str(uuid4()), 'target_version': 1}
    restored = store.rollback(ACTOR, char, rollback, catalog)
    assert restored['state']['hp_current'] == restored['derived']['hit_points'] - 2
    assert any(item['ref'] == 'equipment/shield' for item in restored['state']['inventory'])
    assert store.get_state(ACTOR, char, catalog) == restored
    assert store.rollback(ACTOR, char, rollback, catalog) == restored
    assert store.level_up(ACTOR, char, advance, catalog) == advanced
