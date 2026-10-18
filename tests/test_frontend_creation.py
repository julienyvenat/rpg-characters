"""Real SRD choices drive dependencies; every final payload uses the core validator."""
import pytest

from rpg_characters.api.frontend_forms import creation_form, submitted_choices
from rpg_characters.core.creation import CreationGuide, CreationValidationError


def filled(fields):
    return {field['name']: list(field['selected']) if field['kind'] == 'multiple'
            else [str(field['selected'])] for field in fields}


def build(snapshot, cls='fighter', species='dwarf', background='soldier', changes=None):
    guide = CreationGuide(snapshot)
    defaults, fields = creation_form(guide.options(), 'class/' + cls, 'species/' + species,
                                    'background/' + background, form=changes)
    return guide, defaults, fields, submitted_choices(defaults, fields, filled(fields))


@pytest.mark.parametrize('feat', ['alert', 'magic-initiate', 'skilled'])
def test_human_can_choose_origin_feat_and_its_options(progression_snapshot, feat):
    changes = {'species_choices.origin_feat': ['feat/' + feat]}
    guide, defaults, fields, choices = build(progression_snapshot, species='human', changes=changes)
    assert choices['feats'][1]['ref'] == 'feat/' + feat
    assert any(field['name'] == 'species_choices.origin_feat' for field in fields)
    assert guide.finalize(choices)['validation']['creation_choices_validated']


def test_magic_initiate_selected_list_rebuilds_spell_options(progression_snapshot):
    changes = {'species_choices.origin_feat': ['feat/magic-initiate'],
               'feats.1.choices.spell_list': ['wizard']}
    guide, defaults, fields, choices = build(progression_snapshot, species='human', changes=changes)
    lists = guide.creation['feats']['feat/magic-initiate']['choices']['spell_list']['options']
    for spell_list in lists:
        changes['feats.1.choices.spell_list'] = [spell_list]
        guide, defaults, fields, choices = build(progression_snapshot, species='human', changes=changes)
        assert choices['feats'][1]['choices']['spell_list'] == [spell_list]
        assert guide.finalize(choices)['validation']['creation_choices_validated']


@pytest.mark.parametrize('cls,key,selection', [('cleric','divine_order','thaumaturge'),
                                             ('druid','primal_order','magician'),
                                             ('warlock','invocation','pact_of_the_tome')])
def test_class_branch_and_spell_counts(progression_snapshot, cls, key, selection):
    guide, defaults, fields, choices = build(progression_snapshot, cls=cls,
        changes={'class_choices.' + key: [selection]})
    assert choices['class_choices'][key] == [selection]
    assert guide.finalize(choices)['validation']['creation_choices_validated']
    if cls == 'warlock':
        assert len(choices['class_choices']['tome_cantrips']) == 3
        prepared = set(sum(choices['spells'].values(), []))
        assert not prepared.intersection(choices['class_choices']['tome_cantrips'])


def test_spellbook_prepared_choices_follow_user_selected_book(progression_snapshot):
    guide = CreationGuide(progression_snapshot)
    selected = guide.creation['classes']['class/wizard']['spells']['spellbook']['options'][-6:]
    guide, defaults, fields, choices = build(progression_snapshot, cls='wizard',
        changes={'spells.spellbook': selected})
    assert choices['spells']['spellbook'] == selected
    assert set(choices['spells']['prepared']) <= set(selected)
    assert guide.finalize(choices)['validation']['creation_choices_validated']


@pytest.mark.parametrize('cls', ['barbarian', 'bard', 'cleric', 'druid', 'fighter', 'monk',
                                  'paladin', 'ranger', 'rogue', 'sorcerer', 'warlock', 'wizard'])
def test_equipment_packages_and_bound_choices(progression_snapshot, cls):
    guide = CreationGuide(progression_snapshot)
    for package in guide.creation['classes']['class/' + cls]['equipment']:
        guide, defaults, fields, choices = build(progression_snapshot, cls=cls,
            changes={'equipment_alternatives.class': [package], 'equipment_alternatives.background': ['A']})
        assert choices['equipment_alternatives']['class'] == package
        assert guide.finalize(choices)['validation']['creation_choices_validated']


def test_purchases_budget_and_unknown_fields_checked(progression_snapshot):
    guide = CreationGuide(progression_snapshot)
    ref = next(ref for ref, value in guide.creation['purchase_options'].items() if 0 < value['cost_cp'] < 50)
    guide, defaults, fields, choices = build(progression_snapshot, changes={
        'purchases.0.ref': [ref], 'purchases.0.units': ['2']})
    assert choices['purchases'] == [{'ref': ref, 'units': 2}]
    assert guide.finalize(choices)['validation']['creation_choices_validated']
    values = filled(fields)
    values['purchases.0.units'] = ['1000000']
    with pytest.raises(CreationValidationError): guide.finalize(submitted_choices(defaults, fields, values))
    values['unexpected'] = ['x']
    with pytest.raises(ValueError): submitted_choices(defaults, fields, values)


def test_roll_reference_preserved_but_untrusted_roll_rejected(progression_snapshot):
    guide, defaults, fields, choices = build(progression_snapshot,
        changes={'roll_id': ['not-a-server-roll'], 'ability_method': ['rolled']})
    assert choices['roll_id'] == 'not-a-server-roll'
    with pytest.raises(CreationValidationError): guide.finalize(choices)


def test_changed_skills_rebuild_expertise_subset(progression_snapshot):
    guide = CreationGuide(progression_snapshot)
    selected = guide.creation['classes']['class/rogue']['skills']['options'][-4:]
    guide, defaults, fields, choices = build(progression_snapshot, cls='rogue',
        changes={'class_skills': selected})
    assert choices['class_skills'] == selected
    assert set(choices['class_choices']['expertise']) <= set(selected + guide.creation['backgrounds']['background/soldier']['skills'])
    assert guide.finalize(choices)['validation']['creation_choices_validated']


def test_inactive_branch_cannot_be_smuggled_in_submission(progression_snapshot):
    guide, defaults, fields, choices = build(progression_snapshot, cls='warlock')
    values = filled(fields)
    values['class_choices.tome_cantrips'] = ['spell/acid-splash']
    with pytest.raises(ValueError): submitted_choices(defaults, fields, values)
