"""Spent counters survive pool removal and maxima reduction without a recovery."""
from copy import deepcopy
from uuid import uuid4

import pytest

from rpg_characters.core.game_state import GameState, Operation, StateAdapter
from rpg_characters.core.progression_adapter import ProgressionAdapter
from rpg_characters.core.character import UnsupportedMechanics
from test_creation_complete import valid_choices
from test_game_state import ACTOR, request
from test_progression_history import advance_request


def adapters(snapshot, cls='fighter'):
    progression = ProgressionAdapter(snapshot, rolls=None, owner=ACTOR['sub'], version=snapshot['data']['version'])
    data, derived = progression.create(valid_choices(snapshot, cls=cls))
    first = StateAdapter(progression, data, derived)
    change = advance_request(snapshot, {'data':data, 'version':1}, 2, class_ref='class/'+cls)['change']
    if cls == 'cleric':
        domains = progression.rules['progression_choices']
        rule = domains['classes']['class/cleric']['spells_by_class_level']['2']
        spells = deepcopy(data['progression']['classes']['class/cleric']['spells'])
        available = sorted(ref for ref in domains['spell_lists'][rule['list_ref']]
                           if 1 <= progression.entities[ref]['data']['level'] <= rule['maximum_spell_level']
                           and ref not in rule['always_prepared'] and ref not in spells['prepared'])
        spells['prepared'] += available[:rule['prepared']-len(spells['prepared'])]
        change['spells'] = spells
    next_data, next_derived = progression.advance(data, change)
    return first, StateAdapter(progression, next_data, next_derived)


def operation(kind, **values):
    return Operation.validate_python(request(1, kind, **values))


def test_action_surge_spent_pool_disappears_then_returns_empty(game_snapshot):
    first, second = adapters(game_snapshot)
    state = second.initial()
    assert state['schema_version'] == '2'
    state = second.apply(state, operation('spend_resource', ref='class/fighter/action_surge'),
                         evidence={'resource_context':{'turn_ref':'turn/'+str(uuid4()),
                                   'action_type':'other', 'spell_ref':None}})
    assert state['class_resources']['class/fighter/action_surge'] == 0
    reduced = first.reconcile(state, second)
    assert 'class/fighter/action_surge' not in reduced['class_resources']
    assert reduced['spent']['class_resources']['class/fighter/action_surge'] == 1
    restored = second.reconcile(reduced, first)
    assert restored['class_resources']['class/fighter/action_surge'] == 0
    assert restored['spent']['class_resources']['class/fighter/action_surge'] == 1


def test_current_hp_survives_reduction_and_death_never_revives(game_snapshot):
    first, second = adapters(game_snapshot)
    state = second.apply(second.initial(), operation('damage', amount=second.derived['hit_points']))
    assert state['spent']['hp_damage'] == second.derived['hit_points']
    lower = first.reconcile(state, second)
    assert lower['hp_current'] == 0
    assert lower['spent']['hp_damage'] == first.derived['hit_points']
    assert second.reconcile(lower, first)['hp_current'] == 0
    lower = first.apply(lower, operation('heal', amount=1))
    assert lower['spent']['hp_damage'] == first.derived['hit_points']-1
    assert lower['hp_current'] == 1
    assert second.reconcile(lower, first)['hp_current'] == 1
    dead = first.apply(first.initial(), operation('exhaustion', delta=6))
    after = second.reconcile(dead, first)
    assert after['hp_current'] == 0
    assert after['spent']['hp_damage'] >= second.derived['hit_points']


def test_spell_slot_debt_above_smaller_pool_is_retained(game_snapshot):
    first, second = adapters(game_snapshot, 'cleric')
    state = second.initial()
    for _ in range(second.derived['spell_slots'][0]):
        state = second.apply(state, operation('spend_slot', pool='spellcasting', level=1))
    lower = first.reconcile(state, second)
    assert lower['spell_slots'][0] == 0
    assert lower['spent']['spell_slots'][0] == second.derived['spell_slots'][0]
    assert second.reconcile(lower, first)['spell_slots'][0] == 0


def test_schema1_serialization_and_operations_keep_exact_legacy_format(progression_snapshot):
    first, _ = adapters(progression_snapshot)
    legacy = first.initial()
    assert legacy['schema_version'] == '1'
    assert 'spent' not in legacy
    assert GameState.model_validate(legacy).model_dump() == legacy
    assert 'spent' not in first.apply(legacy, operation('damage', amount=1))


@pytest.mark.parametrize('change', [
    {'hp_damage':True}, {'hp_damage':-1}, {'hp_damage':1000001},
    {'spell_slots':[0]*8}, {'hit_dice':{'20':1}},
    {'class_resources':{'class/fighter/private-counter':1}},
    {'unknown':0},
])
def test_spent_counters_strict_and_refs_bounded_by_catalogue(game_snapshot, change):
    first, _ = adapters(game_snapshot)
    state = first.initial()
    state['spent'].update(change)
    with pytest.raises(ValueError): first.validate(state)


def test_inconsistent_remaining_counter_and_missing_schema2_debt_refused(game_snapshot):
    first, _ = adapters(game_snapshot)
    state = first.initial()
    wrong = deepcopy(state)
    wrong['spent']['hp_damage'] = 1
    with pytest.raises(ValueError): first.validate(wrong)
    del state['spent']
    with pytest.raises(ValueError): first.validate(state)


def test_damage_temporary_absorption_healing_and_partial_recovery_update_debts(game_snapshot):
    first, second = adapters(game_snapshot)
    state = first.apply(first.initial(), operation('temporary_hp', amount=3))
    state = first.apply(state, operation('damage', amount=5))
    assert state['spent']['hp_damage'] == 2
    state = first.apply(state, operation('heal', amount=1))
    assert state['spent']['hp_damage'] == 1
    state = first.apply(state, operation('spend_resource', ref='class/fighter/second_wind'))
    assert state['spent']['class_resources']['class/fighter/second_wind'] == 1
    # The retired resource has no current entitlement or recovery proof.
    state['spent']['class_resources']['class/fighter/action_surge'] = 1
    state = first.validate(state)
    proof = {'rest_id':str(uuid4()), 'trusted':{
        'started_at':0,'ended_at':28800,'initial_hp':state['hp_current'],
        'sleep_seconds':21600,'light_activity_seconds':7200,'interruptions':[],
        'resumed':False,'previous_long_rest_end':None,'already_completed':False}}
    recovered = first.apply(state, operation('long_rest'), evidence=proof)
    assert recovered['spent']['hp_damage'] == 0
    assert recovered['spent']['class_resources']['class/fighter/second_wind'] == 0
    assert recovered['spent']['class_resources']['class/fighter/action_surge'] == 1
    assert second.reconcile(recovered, first)['class_resources']['class/fighter/action_surge'] == 0


def test_resource_action_preconditions_require_complete_server_context(game_snapshot):
    _, second = adapters(game_snapshot)
    state = second.initial()
    spend = operation('spend_resource', ref='class/fighter/action_surge')
    for context in (None, {}, {'resource_context':{'turn_ref':None,'action_type':'other','spell_ref':None}},
                    {'resource_context':{'turn_ref':'turn/'+str(uuid4()),'action_type':'magic','spell_ref':None}}):
        with pytest.raises((ValueError, UnsupportedMechanics)):
            second.apply(state, spend, evidence=context)
    assert state == second.initial()


def test_short_rest_partial_recharge_does_not_erase_truncated_debt(game_snapshot):
    first, higher = adapters(game_snapshot)
    for level in (3,4):
        change = advance_request(game_snapshot, {'data':higher.data, 'version':1}, level)['change']
        data, derived = higher.adapter.advance(higher.data, change)
        higher = StateAdapter(higher.adapter, data, derived)
    state = higher.initial()
    for _ in range(3):
        state = higher.apply(state, operation('spend_resource', ref='class/fighter/second_wind'))
    reduced = first.reconcile(state, higher)
    assert reduced['class_resources']['class/fighter/second_wind'] == 0
    assert reduced['spent']['class_resources']['class/fighter/second_wind'] == 3
    proof = {'rest_id':str(uuid4()), 'trusted':{
        'started_at':0,'ended_at':3600,'initial_hp':reduced['hp_current'],
        'sleep_seconds':0,'light_activity_seconds':3600,'interruptions':[],
        'resumed':False,'previous_long_rest_end':None,'already_completed':False}}
    recovered = first.apply(reduced, operation('short_rest'), evidence=proof)
    assert recovered['spent']['class_resources']['class/fighter/second_wind'] == 2
    assert recovered['class_resources']['class/fighter/second_wind'] == 0
    assert higher.reconcile(recovered, first)['class_resources']['class/fighter/second_wind'] == 1


def test_hit_die_healing_reduces_damage_and_decrements_pool_debt(game_snapshot):
    first, _ = adapters(game_snapshot)
    state = first.apply(first.initial(), operation('damage', amount=5))
    rest_id = str(uuid4())
    result = first.apply(state, operation('spend_hit_die', die=10, rest_operation_id=rest_id),
                         evidence={'server_roll':1, 'rest_operation_id':rest_id})
    assert result['spent']['hit_dice']['10'] == 1
    assert result['hit_dice']['10'] == 0
    assert result['spent']['hp_damage'] == 3
    assert result['hp_current'] == first.derived['hit_points']-3


@pytest.mark.parametrize('amount', [1, 6, 100])
def test_healing_after_reduced_maximum_has_no_hidden_negative_hp(game_snapshot, amount):
    first, second = adapters(game_snapshot)
    wounded = second.apply(second.initial(), operation('damage', amount=second.derived['hit_points']))
    reduced = first.reconcile(wounded, second)
    healed = first.apply(reduced, operation('heal', amount=amount))
    expected = min(amount, first.derived['hit_points'])
    assert healed['hp_current'] == expected
    assert healed['spent']['hp_damage'] == first.derived['hit_points'] - expected
    assert second.reconcile(healed, first)['hp_current'] == expected


def test_hit_die_after_reduced_maximum_heals_real_current_hp(game_snapshot):
    first, second = adapters(game_snapshot)
    wounded = second.apply(second.initial(), operation('damage', amount=second.derived['hit_points']))
    reduced = first.reconcile(wounded, second)
    rest_id = str(uuid4())
    healed = first.apply(reduced, operation('spend_hit_die', die=10, rest_operation_id=rest_id),
                         evidence={'server_roll':1, 'rest_operation_id':rest_id})
    assert healed['hp_current'] == 2
    assert healed['spent']['hp_damage'] == first.derived['hit_points'] - 2


def test_hidden_negative_hp_is_not_a_valid_persisted_counter(game_snapshot):
    first, _ = adapters(game_snapshot)
    state = first.initial()
    state['hp_current'] = 0
    state['spent']['hp_damage'] = first.derived['hit_points'] + 1
    with pytest.raises(ValueError):
        first.validate(state)
