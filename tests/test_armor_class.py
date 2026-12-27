"""YVE-325: armour class of a progression sheet, computed from the equipment actually worn."""
from copy import deepcopy
from uuid import uuid4

import pytest

from rpg_characters.core.armor import armor_class
from test_api_characters import headers
from test_rules_context import api, wizard  # noqa: F401  (fixture)
from test_skeleton import identity  # noqa: F401  (fixture)

SCORES = {'strength': 10, 'dexterity': 18, 'constitution': 16, 'intelligence': 8, 'wisdom': 14, 'charisma': 12}


def sheet(*classes, **changes):
    return {'class_levels': ['class/' + name for name in classes], 'abilities': dict(SCORES), 'feats': [],
            'classes': {'class/' + name: {'choices': {}} for name in classes}, 'subclasses': {}} | changes


def worn(*refs):
    return {'inventory': [{'ref': 'equipment/' + ref, 'quantity': 1, 'equipped': True} for ref in refs]}


@pytest.fixture
def compute(progression_snapshot):
    mechanics = progression_snapshot['data']['mechanics']
    return lambda progression, state: armor_class(progression, state, mechanics['rules'], mechanics['entities'])


@pytest.mark.parametrize(('classes', 'equipment', 'expected'), [
    (('fighter',), (), 14),                                  # 10 + DEX
    (('fighter',), ('shield',), 16),
    (('fighter',), ('studded-leather-armor',), 16),          # light: full DEX
    (('fighter',), ('half-plate-armor',), 17),               # medium: DEX capped at +2
    (('fighter',), ('chain-mail',), 16),                     # heavy: no DEX
    (('fighter',), ('plate-armor', 'shield'), 20),
    (('fighter',), ('longsword',), 14),                      # a weapon changes nothing
    (('barbarian',), (), 17),                                # 10 + DEX + CON
    (('barbarian',), ('shield',), 19),
    (('barbarian',), ('half-plate-armor',), 17),             # worn armour replaces the class formula
    (('monk',), (), 16),                                     # 10 + DEX + WIS
    (('monk',), ('shield',), 16),                            # formula lost with a shield: 10 + DEX + 2
    (('barbarian', 'monk'), (), 17),                         # multiclass: one formula, never both
])
def test_armor_class_follows_the_worn_equipment(compute, classes, equipment, expected):
    assert compute(sheet(*classes), worn(*equipment)) == (expected, None)


def test_heavy_armor_ignores_a_negative_dexterity(compute):
    clumsy = sheet('fighter', abilities=SCORES | {'dexterity': 8})
    assert compute(clumsy, worn('chain-mail')) == (16, None)
    assert compute(clumsy, worn('half-plate-armor')) == (14, None)


@pytest.mark.parametrize('source', ['choices', 'additional', 'subclass_choices'])
def test_defense_style_needs_armor(compute, source):
    fighter = sheet('fighter', classes={'class/fighter': {source: {'fighting_style': ['feat/defense']}}})
    assert compute(fighter, worn('chain-mail')) == (17, None)
    assert compute(fighter, worn('shield')) == (16, None)
    assert compute(sheet('fighter', feats=[{'ref': 'feat/defense'}]), worn('chain-mail')) == (17, None)


def test_draconic_sorcery_formula(compute):
    sorcerer = sheet('sorcerer', 'sorcerer', 'sorcerer', subclasses={'class/sorcerer': 'subclass/draconic-sorcery'})
    assert compute(sorcerer, worn()) == (15, None)
    assert compute(sheet('sorcerer'), worn()) == (14, None)


def test_only_equipped_items_count(compute):
    state = worn('plate-armor')
    state['inventory'][0]['equipped'] = False
    assert compute(sheet('fighter'), state) == (14, None)


def codex_item(rules_ref, equipped=True):
    return {'inventory': [{'ref': 'codex:item/relic', 'quantity': 1, 'equipped': equipped, 'codex_item': {
        'id': 'item/relic', 'universe_id': 'universe/test', 'category': 'armor', 'rules_ref': rules_ref}}]}


def test_codex_items_are_read_through_their_rules_reference(compute):
    assert compute(sheet('fighter'), codex_item('rules:equipment/chain-mail')) == (16, None)
    # A worn item whose effects are unknown makes the value unknown: nothing is approximated.
    for ref in (None, 'rules:magic_item/ring-of-protection', 'rules:equipment/unknown'):
        assert compute(sheet('fighter'), codex_item(ref)) == (None, 'unsupported_equipped_item')
        assert compute(sheet('fighter'), codex_item(ref, equipped=False)) == (14, None)


def test_missing_state_or_rule_is_reported(compute, progression_snapshot):
    assert compute(sheet('fighter'), {}) == (None, 'game_state_not_initialized')
    mechanics = deepcopy(progression_snapshot['data']['mechanics'])
    del mechanics['rules']['armor']
    assert armor_class(sheet('fighter'), worn(), mechanics['rules'], mechanics['entities']) == (None, 'missing_armor_rule')


def test_rules_context_exposes_the_armor_class(api):  # noqa: F811
    client, token, store, snapshot, _ = api
    _, ident, _ = wizard(client, token, snapshot, store)
    context = client.get(f'/api/v1/characters/{ident}/rules-context', headers=headers(token)).json()
    dexterity = context['creature']['abilities']['dex']
    assert context['creature']['armor_class'] == 10 + (dexterity - 10) // 2
    assert 'armor_class' not in context['unavailable']


def test_rules_context_without_game_state_has_no_armor_class(api):  # noqa: F811
    from test_api_characters import create
    from test_creation_complete import valid_choices
    client, token, _, snapshot, _ = api
    char, _ = create(client, token, snapshot, choices=valid_choices(snapshot, cls='wizard'), name='Sans état ' + str(uuid4())[:8])
    context = client.get('/api/v1/characters/' + char['id'].split('/')[-1] + '/rules-context', headers=headers(token)).json()
    assert 'armor_class' not in context['creature']
    assert context['unavailable']['armor_class'] == 'game_state_not_initialized'
