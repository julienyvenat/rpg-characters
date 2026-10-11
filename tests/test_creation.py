from copy import deepcopy

import pytest

from rpg_characters.core.creation import CreationGuide, CreationValidationError
from rpg_characters.core.rules import RulesError


def choices(snapshot):
    entities = snapshot['data']['mechanics']['entities']
    skills = entities['class/fighter']['data']['skill_proficiencies']
    return {
        'class_ref': 'class/fighter', 'species_ref': 'species/human',
        'background_ref': 'background/sage', 'class_skills': skills['options'][:skills['choose']],
        'ability_method': 'standard_array',
        'base_abilities': dict(zip(('strength', 'dexterity', 'constitution', 'intelligence', 'wisdom', 'charisma'),
                                  (15, 14, 13, 12, 10, 8))),
        'background_increases': {'intelligence': 2, 'wisdom': 1},
    }


def test_real_catalogue_choices_and_provenance(snapshot):
    guide = CreationGuide(snapshot)
    options = guide.options()
    fighter = next(item for item in options['classes'] if item['ref'] == 'class/fighter')
    assert fighter['label'] == snapshot['data']['labels']['class/fighter']
    assert fighter['choices']['skill_proficiencies']['choose'] == 2
    assert options['standard_array'] == [15, 14, 13, 12, 10, 8]
    result = guide.validate_choices(choices(snapshot))
    assert result['abilities']['intelligence'] == 14
    assert result['abilities']['wisdom'] == 11
    assert result['background_feat'] == 'feat/magic-initiate'
    assert result['validation']['complete_character_creation'] is False
    assert result['provenance']['sha256'] == snapshot['data']['sha256']
    with pytest.raises(CreationValidationError) as error:
        guide.finalize(choices(snapshot))
    assert error.value.issues[0]['path'] == 'finalize'


def test_point_buy_budget_and_three_increases(snapshot):
    guide = CreationGuide(snapshot)
    value = choices(snapshot)
    value['ability_method'] = 'point_buy'
    value['base_abilities'] = dict.fromkeys(value['base_abilities'], 8)
    value['background_increases'] = {'constitution': 1, 'intelligence': 1, 'wisdom': 1}
    assert guide.validate_choices(value)['abilities']['constitution'] == 9
    value['base_abilities'] = dict.fromkeys(value['base_abilities'], 15)
    with pytest.raises(CreationValidationError) as error:
        guide.validate_choices(value)
    assert error.value.issues[0]['code'] == 'invalid_budget'


@pytest.mark.parametrize('change,code', [
    ({'class_ref': 'species/human'}, 'unknown_reference'),
    ({'species_ref': 'species/private-name'}, 'unknown_reference'),
    ({'background_ref': 'background/unknown'}, 'unknown_reference'),
    ({'class_skills': ['secret', 'secret']}, 'invalid_skills'),
    ({'background_increases': {'strength': 2, 'wisdom': 1}}, 'invalid_increases'),
    ({'background_increases': {'intelligence': True, 'wisdom': 1}}, 'invalid_input'),
    ({'ability_method': 'rolled'}, 'unsupported_mechanics'),
    ({'private-secret': 'hidden'}, 'invalid_input'),
])
def test_invalid_choices_are_localized_and_private(snapshot, change, code):
    en = CreationGuide(snapshot)
    french = deepcopy(snapshot)
    french['lang'] = 'fr'
    fr = CreationGuide(french, 'fr')
    issues = []
    for guide in (en, fr):
        with pytest.raises(CreationValidationError) as error:
            guide.validate_choices(choices(snapshot) | change)
        issue = error.value.issues[0]
        assert issue['code'] == code
        assert 'secret' not in str(error.value.issues)
        issues.append(issue)
    assert issues[0]['path'] == issues[1]['path']
    assert issues[0]['message'] != issues[1]['message']


def test_invalid_array_and_snapshot_rejected(snapshot):
    guide = CreationGuide(snapshot)
    value = choices(snapshot)
    value['base_abilities']['strength'] = 14
    with pytest.raises(CreationValidationError) as error:
        guide.validate_choices(value)
    assert error.value.issues[0]['code'] == 'invalid_array'
    snapshot['data']['mechanics']['rules']['point_buy']['budget'] = 100
    with pytest.raises(RulesError):
        CreationGuide(snapshot)
