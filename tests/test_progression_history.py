"""Real pinned SRD transitions persist once, replay safely and roll back atomically."""
from copy import deepcopy
from uuid import uuid4

import pytest
from sqlmodel import Session, create_engine, select

from rpg_characters.core.character import Character
from rpg_characters.core.creation import CreationValidationError
from rpg_characters.core.creation_rolls import AbilityRoll
from rpg_characters.core.history import Revision, VersionConflict
from rpg_characters.core.progression_history import ProgressionHistory
from test_creation_complete import valid_choices
from test_history import principal


@pytest.fixture
def progression_store(tmp_path):
    engine = create_engine('sqlite:///' + str(tmp_path/'progression.sqlite'))
    yield ProgressionHistory(engine)
    engine.dispose()


def advance_request(snapshot, current, level, *, class_ref='class/fighter'):
    domains = snapshot['data']['mechanics']['rules']['progression_choices']
    state = current['data']['progression']
    cls = domains['classes'][class_ref]
    changes = {'class_ref': class_ref, 'choices': {}}
    if level == 3:
        changes['subclass_ref'] = cls['subclass']['options'][0]
    if str(level) in cls['feat_grants_by_class_level']:
        ability = next(name for name, value in state['abilities'].items() if value <= 18)
        changes['feat'] = {'ref': 'feat/ability-score-improvement', 'choices': {}, 'spells': {},
                           'increases': {ability: 2}}
    if 'weapon_mastery' in cls:
        rule = cls['weapon_mastery']
        count = rule['counts_by_class_level'][str(level)]
        changes['weapon_mastery'] = rule['options'][:count]
    return {'expected_version': current['version'], 'operation_id': str(uuid4()), 'change': changes}


def create(store, snapshot):
    choices = valid_choices(snapshot)
    choices['background_increases'] = {'strength': 2, 'constitution': 1}
    return store.create(principal(), choices, snapshot,
                        name='SRD', universe_ref='codex:universe/test')


def test_levels_are_audited_and_rollback_replays_origin_and_steps(progression_store, progression_snapshot):
    store, catalog = progression_store, progression_snapshot
    char = create(store, catalog)
    before = store.get(principal(), char)
    assert before['adapter_version'] == '1.2.0'
    first = advance_request(catalog, before, 2)
    level2 = store.level_up(principal(), char, first, catalog)
    assert store.level_up(principal(), char, first, catalog) == level2
    assert level2['derived']['total_level'] == 2
    assert level2['derived']['hit_points'] == 22  # fighter d10, Con14, dwarf +1/level
    third = advance_request(catalog, level2, 3)
    level3 = store.level_up(principal(), char, third, catalog)
    assert level3['data']['progression']['subclasses'] == {'class/fighter': 'subclass/champion'}
    fourth = advance_request(catalog, level3, 4)
    level4 = store.level_up(principal(), char, fourth, catalog)
    assert level4['derived']['total_level'] == 4
    rollback = {'expected_version': 4, 'operation_id': str(uuid4()), 'target_version': 2}
    restored = store.rollback(principal(), char, rollback, catalog)
    assert restored['version'] == 5
    assert restored['data'] == level2['data']
    assert store.rollback(principal(), char, rollback, catalog) == restored
    rows = store.list(principal(), char)
    assert [row['version'] for row in rows] == [1, 2, 3, 4, 5]
    assert rows[-1]['kind'] == 'rollback' and rows[-1]['restored_version'] == 2
    assert all(row['actor_sub'] == 'user/alice' and row['created_at'] for row in rows)
    assert restored['derived']['validation']['progression_choices_validated'] is True
    assert restored['derived']['validation']['combat_effects_validated'] is False


def test_invalid_choices_metadata_and_ownership_never_append(progression_store, progression_snapshot):
    store, catalog = progression_store, progression_snapshot
    char = create(store, catalog)
    current = store.get(principal(), char)
    request = advance_request(catalog, current, 2)
    for bad in ({'class_ref': 'class/private-secret', 'choices': {}},
                {'class_ref': 'class/bard', 'choices': {}},
                {'class_ref': 'class/fighter', 'choices': {}, 'abilities': {'strength': 30}}):
        with pytest.raises(CreationValidationError) as error:
            store.level_up(principal(), char, request | {'change': bad}, catalog)
        assert 'private-secret' not in str(error.value.issues)
    with pytest.raises(ValueError):
        store.level_up(principal(), char, request | {'expected_version': True}, catalog)
    with pytest.raises(ValueError):
        store.level_up(principal(), char, request | {'owner_sub': 'user/bob'}, catalog)
    for actor in (principal('user/bob'), principal(scopes=())):
        with pytest.raises((PermissionError, LookupError)):
            store.level_up(actor, char, request, catalog)
    assert len(store.list(principal(), char)) == 1
    assert store.get(principal(), char)['version'] == 1


def test_multiclass_has_reduced_grants_and_individual_hit_dice(progression_store, progression_snapshot):
    store, catalog = progression_store, progression_snapshot
    char = create(store, catalog)
    state = store.get(principal(), char)['data']['progression']
    registry = catalog['data']['mechanics']['rules']['progression_choices']['classes']['class/rogue']
    mastery = registry['weapon_mastery']
    choices = {'multiclass_skill': ['sleight_of_hand'], 'expertise': state['skill_proficiencies'][:2],
               'language': ['abyssal']}
    request = {'expected_version': 1, 'operation_id': str(uuid4()),
               'change': {'class_ref': 'class/rogue', 'choices': choices,
                          'weapon_mastery': mastery['options'][:2]}}
    result = store.level_up(principal(), char, request, catalog)
    assert result['derived']['hit_dice'] == {'10': 1, '8': 1}
    assert result['derived']['hit_points'] == 21
    assert 'thieves_cant' in result['data']['progression']['languages']
    assert 'equipment/thieves-tools' in result['data']['progression']['tool_proficiencies']


def test_conflicting_operations_and_corrupt_replay_are_rejected(progression_store, progression_snapshot):
    store, catalog = progression_store, progression_snapshot
    char = create(store, catalog)
    request = advance_request(catalog, store.get(principal(), char), 2)
    store.level_up(principal(), char, request, catalog)
    with pytest.raises(VersionConflict):
        store.level_up(principal(), char, request | {'change': {'class_ref': 'class/wizard', 'choices': {}}}, catalog)
    with Session(store.engine) as session:
        row = session.exec(select(Revision).where(Revision.version == 2)).one()
        corrupt = deepcopy(row.snapshot)
        corrupt['data']['progression']['abilities']['strength'] = 30
        row.snapshot = corrupt
        row.snapshot_sha256 = store._digest(corrupt)
        session.add(row)
        session.commit()
    with pytest.raises(ValueError):
        store.level_up(principal(), char, request, catalog)
    assert store.get(principal(), char)['version'] == 2
    assert len(store.list(principal(), char)) == 2


def test_historical_server_rolls_survive_expiry_but_new_creation_cannot_use_them(progression_store, progression_snapshot):
    from rpg_characters.core.creation import CreationGuide
    store, catalog = progression_store, progression_snapshot
    guide = CreationGuide(catalog, rolls=store.rolls, owner='user/alice')
    roll = guide.generate_rolls()
    value = valid_choices(catalog)
    value.update(ability_method='rolled', roll_id=roll['roll_id'])
    value['base_abilities'] = dict(zip(value['base_abilities'], roll['scores']))
    char = store.create(principal(), value, catalog, name='Roll', universe_ref='codex:universe/test')
    with Session(store.engine) as session:
        row = session.get(AbilityRoll, roll['roll_id'])
        row.expires = 0
        session.add(row)
        session.commit()
    request = {'expected_version': 1, 'operation_id': str(uuid4()), 'target_version': 1}
    assert store.rollback(principal(), char, request, catalog)['version'] == 2
    with pytest.raises(CreationValidationError):
        store.create(principal(), value, catalog, name='Expired', universe_ref='codex:universe/test')


def test_concurrent_advancement_has_one_winner(progression_store, progression_snapshot, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from rpg_characters.core.progression_adapter import ProgressionAdapter
    store, catalog = progression_store, progression_snapshot
    char = create(store, catalog)
    current = store.get(principal(), char)
    barrier = Barrier(2)
    original = ProgressionAdapter.advance
    def advance(self, *args):
        result = original(self, *args)
        barrier.wait(timeout=5)
        return result
    monkeypatch.setattr(ProgressionAdapter, 'advance', advance)
    def run(_):
        try:
            return store.level_up(principal(), char, advance_request(catalog, current, 2), catalog)['version']
        except VersionConflict:
            return 'conflict'
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run, range(2)))
    assert sorted(results, key=str) == [2, 'conflict']
    assert [row['version'] for row in store.list(principal(), char)] == [1, 2]
