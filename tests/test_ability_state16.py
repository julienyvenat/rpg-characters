"""Ability charges are replayable and removal never erases spent uses."""
from uuid import uuid4

import pytest

from rpg_characters.core.game_state import GameState, Operation
from test_state_debts import adapters


def op(kind, ref, **fields):
    return Operation.validate_python({'kind': kind, 'ref': ref, 'expected_version': 1,
                                      'operation_id': str(uuid4()), **fields})


def test_grant_use_remove_regrant_keeps_debt_and_restore_is_explicit(game_snapshot):
    adapter, _ = adapters(game_snapshot)
    state = adapter.initial()
    ref = 'codex:ability/night-sight'
    evidence = {'ability': {'ref': ref, 'source': 'codex', 'granted_by': 'user/gm',
                            'max_uses': 2, 'recharge': 'long_rest', 'spent': 0}}
    state = adapter.apply(state, op('grant_ability', ref), evidence=evidence)
    assert state['schema_version'] == '3'
    state = adapter.apply(state, op('use_ability', ref, amount=2))
    with pytest.raises(ValueError, match='Insufficient'):
        adapter.apply(state, op('use_ability', ref))
    state = adapter.apply(state, op('remove_ability', ref))
    assert state['abilities'] == [] and state['ability_debts'][ref] == 2
    state = adapter.apply(state, op('grant_ability', ref), evidence=evidence)
    assert state['abilities'][0]['spent'] == 2
    state = adapter.apply(state, op('restore_ability', ref, reason='GM ruling'))
    assert state['abilities'][0]['spent'] == state['ability_debts'][ref] == 0
    assert GameState.model_validate(state).model_dump() == state


def test_marked_items_need_unique_single_instance(game_snapshot):
    adapter, _ = adapters(game_snapshot)
    state = adapter.initial()
    state['inventory'].append({'ref': 'equipment/rope', 'quantity': 2, 'equipped': False,
                               'binding': 'quest', 'instance_id': str(uuid4())})
    with pytest.raises(ValueError):
        adapter.validate(state)


def test_unlimited_ability_use_only_writes_history_not_charges(game_snapshot):
    adapter, _ = adapters(game_snapshot)
    ref = 'rules:feat/alert'
    state = adapter.apply(adapter.initial(), op('grant_ability', ref), evidence={
        'ability': {'ref': ref, 'source': 'rules', 'granted_by': 'user/gm',
                    'max_uses': None, 'recharge': None, 'spent': 0}})
    used = adapter.apply(state, op('use_ability', ref, amount=3))
    assert used['abilities'][0]['spent'] == used['ability_debts'][ref] == 0
