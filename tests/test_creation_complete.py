"""SRD creation acceptance matrix plus adversarial cross-step checks."""
from copy import deepcopy

import httpx
import pytest
from sqlmodel import create_engine, Session, select

from rpg_characters.config import Settings
from rpg_characters.core.character import DndAdapter
from rpg_characters.core.creation import CreationGuide, CreationValidationError
from rpg_characters.core.creation_rolls import AbilityRolls, AbilityRoll
from rpg_characters.core.mechanics import CREATION_VERSION, CREATION_SHA256, get_mechanics, PinnedMechanics
from rpg_characters.core.rules import RestTransport, RulesClient, RulesError


def valid_choices(snapshot, cls='fighter', species='dwarf', background='soldier', **overrides):
    rules = snapshot['data']['mechanics']['rules']
    creation = rules['creation']
    entry = creation['classes']['class/' + cls]
    bg = creation['backgrounds']['background/' + background]
    origin = creation['species']['species/' + species]
    species_choices = {key: rule['options'][:rule['count']] for key, rule in origin['choices'].items()}
    if 'origin_feat' in species_choices:
        species_choices['origin_feat'] = ['feat/skilled']
    feats = []
    for ref in [bg['feat']['ref'], *species_choices.get('origin_feat', [])]:
        feat = creation['feats'][ref]
        chosen = {key: rule['options'][:rule['count']] for key, rule in feat['choices'].items()}
        if ref == 'feat/magic-initiate' and bg['feat'].get('spell_list'):
            chosen['spell_list'] = [bg['feat']['spell_list']]
        groups = feat.get('spells_by_list', {}).get(chosen.get('spell_list', [None])[0], {})
        feats.append({'ref': ref, 'choices': chosen,
                      'spells': {key: rule['options'][:rule['count']] for key, rule in groups.items()}})
    skills = entry['skills']['options'][:entry['skills']['count']]
    all_skills = set(skills + bg['skills'] + species_choices.get('skill', []) + species_choices.get('keen_senses', []))
    for feat in feats:
        all_skills.update(ref for ref in feat['choices'].get('proficiencies', []) if ref in creation['skills'])
    class_choices = {}
    for key, rule in entry['choices'].items():
        if rule.get('requires'):
            continue
        options = rule['options']
        if rule.get('subset_of') == 'skill_proficiencies':
            options = [ref for ref in options if ref in all_skills]
        if rule.get('exclude_granted'):
            options = [ref for ref in options if ref not in ['common', *creation['languages']['choose']['options'][:2], *entry.get('granted_languages', [])]]
        class_choices[key] = options[:rule['count']]
    class_choices.update(overrides.get('class_choices', {}))
    spells = {}
    if 'spellbook' in entry['spells']:
        rule = entry['spells']['spellbook']
        spells['spellbook'] = rule['options'][:rule['count']]
    for key, rule in entry['spells'].items():
        if key == 'always_prepared':
            continue
        count = rule['count']
        for choice, counts in rule.get('count_by_choice', {}).items():
            count = counts[class_choices[choice][0]]
        options = spells['spellbook'] if rule.get('subset_of') == 'spellbook' else rule['options']
        spells[key] = options[:count]
    abilities = dict(zip(rules['abilities'], rules['standard_array']))
    return {
        'class_ref': 'class/' + cls, 'species_ref': 'species/' + species,
        'background_ref': 'background/' + background, 'size': origin['sizes'][0],
        'class_skills': skills, 'ability_method': 'standard_array', 'base_abilities': abilities,
        'background_increases': dict(zip(bg['ability_options'][:2], [2, 1])),
        'languages': creation['languages']['choose']['options'][:2],
        'species_choices': species_choices,
        'background_choices': {key: rule['options'][:rule['count']] for key, rule in bg['choices'].items()},
        'class_choices': class_choices, 'feats': feats, 'spells': spells,
        'equipment_alternatives': {'class': list(entry['equipment'])[-1], 'background': 'B'},
    }


def test_all_srd_class_species_background_combinations(creation_snapshot):
    creation = creation_snapshot['data']['mechanics']['rules']['creation']
    guide = CreationGuide(creation_snapshot)
    tested = 0
    for cls in creation['classes']:
        for species in creation['species']:
            for bg in creation['backgrounds']:
                result = guide.finalize(valid_choices(creation_snapshot, cls.split('/')[1], species.split('/')[1], bg.split('/')[1]))
                assert result['validation']['finalized'] is True
                assert result['validation']['creation_choices_validated'] is True
                assert result['validation']['complete_character_creation'] is False
                assert result['provenance']['sha256'] == CREATION_SHA256
                tested += 1
    assert tested == 12 * 9 * 4


def reject(snapshot, value, path):
    for lang in ('en', 'fr'):
        local = deepcopy(snapshot)
        local['lang'] = lang
        with pytest.raises(CreationValidationError) as error:
            CreationGuide(local, lang).finalize(value)
        assert path in [issue['path'] for issue in error.value.issues]
        assert 'private-secret' not in str(error.value.issues)


@pytest.mark.parametrize('field,bad,path', [
    ('languages', ['common', 'abyssal'], 'languages'),
    ('languages', ['elvish', 'elvish'], 'languages'),
    ('class_skills', ['private-secret'], 'class_skills'),
    ('class_ref', 'species/human', 'class_ref'),
    ('class_choices', {}, 'class_choices'),
    ('species_choices', {'private-secret': []}, 'origin'),
    ('background_choices', {}, 'origin'),
    ('spells', {'prepared': ['spell/fireball']}, 'spells'),
    ('equipment_alternatives', {'class': 'private-secret', 'background': 'B'}, 'equipment'),
    ('equipment_choices', {'class': {'private-secret': []}}, 'equipment'),
    ('purchases', [{'ref': 'equipment/plate', 'units': 1}], 'equipment'),
    ('purchases', [{'ref': 'equipment/musical-instrument', 'units': 1}], 'equipment'),
    ('purchases', [{'ref': 'equipment/arrow', 'units': True}], 'purchases'),
    ('roll_id', 'private-secret', 'roll_id'),
    ('server_rolls', [[6, 6, 6, 6]] * 6, 'choices'),
])
def test_invalid_and_unknown_inputs(creation_snapshot, field, bad, path):
    value = valid_choices(creation_snapshot)
    value[field] = bad
    reject(creation_snapshot, value, path)


def test_caster_spell_counts_book_and_orders(creation_snapshot):
    guide = CreationGuide(creation_snapshot)
    wizard = valid_choices(creation_snapshot, 'wizard')
    result = guide.finalize(wizard)
    assert len(result['spells']['spellbook']) == 6
    assert len(result['spells']['prepared']) == 4
    wizard['spells']['prepared'][-1] = next(ref for ref in guide.creation['classes']['class/wizard']['spells']['prepared']['options'] if ref not in wizard['spells']['spellbook'])
    reject(creation_snapshot, wizard, 'spells')
    cleric = valid_choices(creation_snapshot, 'cleric', class_choices={'divine_order': ['thaumaturge']})
    assert len(guide.finalize(cleric)['spells']['cantrips']) == 4
    cleric['spells']['cantrips'].pop()
    reject(creation_snapshot, cleric, 'spells')
    ranger = valid_choices(creation_snapshot, 'ranger')
    assert guide.finalize(ranger)['spells']['always_prepared'] == ['spell/hunters-mark']
    ranger['spells']['prepared'][0] = 'spell/hunters-mark'
    reject(creation_snapshot, ranger, 'spells')


def test_rogue_expertise_and_language_exclusions(creation_snapshot):
    value = valid_choices(creation_snapshot, 'rogue')
    guide = CreationGuide(creation_snapshot)
    result = guide.finalize(value)
    assert 'thieves_cant' in result['languages']
    value['class_choices']['language'] = [value['languages'][0]]
    reject(creation_snapshot, value, 'class_choices')
    value = valid_choices(creation_snapshot, 'rogue')
    value['class_choices']['expertise'] = ['animal_handling', 'performance']
    reject(creation_snapshot, value, 'class_choices')


def test_origin_feat_repeatability_and_fixed_list(creation_snapshot):
    value = valid_choices(creation_snapshot, background='sage')
    value['feats'][0]['choices']['spell_list'] = ['cleric']
    reject(creation_snapshot, value, 'origin')
    value = valid_choices(creation_snapshot, species='human', background='criminal')
    value['species_choices']['origin_feat'] = ['feat/alert']
    value['feats'][1] = deepcopy(value['feats'][0])
    reject(creation_snapshot, value, 'origin')


def test_equipment_bindings_variants_and_ammunition(creation_snapshot):
    guide = CreationGuide(creation_snapshot)
    value = valid_choices(creation_snapshot, 'monk')
    value['equipment_alternatives'] = {'class': 'A', 'background': 'A'}
    result = guide.finalize(value)
    refs = {item['ref'] for item in result['equipment']['items']}
    assert 'equipment/musical-instrument#' + value['class_choices']['tools'][0] in refs
    assert 'equipment/gaming-set#' + value['background_choices']['tool'][0] in refs
    value = valid_choices(creation_snapshot)
    value['purchases'] = [{'ref': 'equipment/arrows', 'units': 2}]
    result = guide.finalize(value)
    assert next(item['quantity'] for item in result['equipment']['items'] if item['ref'] == 'equipment/arrows') == 40
    value['purchases'][0]['units'] = 1000000
    reject(creation_snapshot, value, 'equipment')


def test_rolls_persist_bind_player_expire_and_disallow_forgery(creation_snapshot, tmp_path):
    engine = create_engine('sqlite:///' + str(tmp_path/'rolls.sqlite'))
    store = AbilityRolls(engine)
    guide = CreationGuide(creation_snapshot, rolls=store, owner='player-a')
    rolled = guide.generate_rolls()
    assert len(rolled['dice']) == 6
    assert all(len(row) == 4 and all(1 <= die <= 6 for die in row) for row in rolled['dice'])
    value = valid_choices(creation_snapshot)
    value.update(ability_method='rolled', roll_id=rolled['roll_id'])
    value['base_abilities'] = dict(zip(value['base_abilities'], rolled['scores']))
    assert guide.finalize(value)['validation']['creation_choices_validated']
    recreated = CreationGuide(creation_snapshot, rolls=AbilityRolls(engine), owner='player-a')
    assert recreated.finalize(value) == guide.finalize(value)
    for owner in ('player-b', None):
        with pytest.raises(CreationValidationError):
            CreationGuide(creation_snapshot, rolls=store, owner=owner).finalize(value)
    with Session(engine) as session:
        record = session.get(AbilityRoll, rolled['roll_id'])
        record.expires = 0
        session.add(record)
        session.commit()
    with pytest.raises(CreationValidationError):
        guide.finalize(value)
    with pytest.raises(CreationValidationError):
        CreationGuide(creation_snapshot).generate_rolls()
    engine.dispose()


def test_reviewed_versions_are_explicit_and_caches_are_separate(snapshot, creation_snapshot, tmp_path):
    observed = []
    def handler(request):
        version = request.url.params['version']
        observed.append(version)
        return httpx.Response(200, json=snapshot if version == '1.0.0' else creation_snapshot)
    settings = Settings(tmp_path)
    client = RulesClient(settings, RestTransport(settings, httpx.MockTransport(handler)))
    try:
        assert get_mechanics(client)['data']['version'] == '1.0.0'
        assert get_mechanics(client, version=CREATION_VERSION)['data']['version'] == CREATION_VERSION
        assert get_mechanics(client)['data']['version'] == '1.0.0'
        assert observed == ['1.0.0', '1.1.0']
        with Session(client.engine) as session:
            assert len(session.exec(select(PinnedMechanics)).all()) == 2
    finally:
        client.close()
    mismatched = RulesClient(Settings(tmp_path/'mismatch'), RestTransport(settings, httpx.MockTransport(lambda request: httpx.Response(200, json=creation_snapshot))))
    try:
        with pytest.raises(RulesError):
            get_mechanics(mismatched)
        with pytest.raises(RulesError):
            DndAdapter().compute({}, creation_snapshot)
    finally:
        mismatched.close()


def test_tome_prerequisites_and_excluded_prepared_spells(creation_snapshot):
    guide = CreationGuide(creation_snapshot)
    value = valid_choices(creation_snapshot, 'warlock')
    rules = guide.creation['classes']['class/warlock']['choices']
    value['class_choices']['invocation'] = ['pact_of_the_tome']
    prepared = set(value['spells']['prepared'] + value['spells']['cantrips'])
    for key in ('tome_cantrips', 'tome_rituals'):
        rule = rules[key]
        value['class_choices'][key] = [ref for ref in rule['options'] if ref not in prepared][:rule['count']]
    assert guide.finalize(value)['class_choices']['invocation'] == ['pact_of_the_tome']
    valid = deepcopy(value)
    value['class_choices']['tome_cantrips'][0] = value['spells']['cantrips'][0]
    reject(creation_snapshot, value, 'class_choices')
    value = valid
    value['class_choices']['invocation'] = ['eldritch_mind']
    reject(creation_snapshot, value, 'class_choices')
    value['class_choices']['invocation'] = ['pact_of_the_tome']
    overlap = next(ref for ref in rules['tome_rituals']['options'] if ref in guide.creation['classes']['class/warlock']['spells']['prepared']['options'])
    value['spells']['prepared'][0] = overlap
    value['class_choices']['tome_rituals'][0] = overlap
    reject(creation_snapshot, value, 'class_choices')


def test_holy_symbol_variants_do_not_merge_sources(creation_snapshot):
    guide = CreationGuide(creation_snapshot)
    value = valid_choices(creation_snapshot, 'cleric', background='acolyte')
    value['equipment_alternatives'] = {'class': 'A', 'background': 'A'}
    value['equipment_choices'] = {'class': {'holy_symbol': ['emblem']}, 'background': {'holy_symbol': ['reliquary']}}
    result = guide.finalize(value)
    inventory = {item['ref']: item['quantity'] for item in result['equipment']['items']}
    assert inventory['equipment/holy-symbol#emblem'] == 1
    assert inventory['equipment/holy-symbol#reliquary'] == 1
    result['class_grants']['divine_order']['armor_training'].append('private-secret')
    assert 'private-secret' not in str(guide.finalize(value))


def test_ability_error_categories_and_point_budget(creation_snapshot):
    value = valid_choices(creation_snapshot)
    value['background_increases'] = {'intelligence': 2, 'wisdom': 1}
    reject(creation_snapshot, value, 'background_increases')
    value = valid_choices(creation_snapshot)
    value['base_abilities']['strength'] = 14
    reject(creation_snapshot, value, 'base_abilities')
    value = valid_choices(creation_snapshot)
    value.update(ability_method='point_buy', base_abilities=dict.fromkeys(value['base_abilities'], 15))
    reject(creation_snapshot, value, 'base_abilities')
    value['base_abilities'] = dict.fromkeys(value['base_abilities'], 8)
    assert CreationGuide(creation_snapshot).finalize(value)['abilities']['strength'] == 10


def test_all_starting_packages_and_their_required_choices(creation_snapshot):
    guide = CreationGuide(creation_snapshot)
    for ref, cls in guide.creation['classes'].items():
        for alternative, pack in cls['equipment'].items():
            value = valid_choices(creation_snapshot, ref.split('/')[1])
            value['equipment_alternatives']['class'] = alternative
            value['equipment_choices'] = {'class': {key: rule['options'][:rule['count']] for key, rule in pack.get('choices', {}).items()}}
            result = guide.finalize(value)
            assert result['equipment']['currency_cp'] == pack['currency_cp'] + 5000
            if ref == 'class/wizard':
                assert result['equipment']['feature_items'][0]['id'] == 'spellbook'
    for ref, bg in guide.creation['backgrounds'].items():
        for alternative, pack in bg['equipment'].items():
            value = valid_choices(creation_snapshot, background=ref.split('/')[1])
            value['equipment_alternatives']['background'] = alternative
            value['equipment_choices'] = {'background': {key: rule['options'][:rule['count']] for key, rule in pack.get('choices', {}).items()}}
            result = guide.finalize(value)
            assert result['equipment']['currency_cp'] == 15500 + pack['currency_cp']


def test_multiple_magic_initiate_lists_and_species_grants(creation_snapshot):
    guide = CreationGuide(creation_snapshot)
    value = valid_choices(creation_snapshot, species='human', background='sage')
    value['species_choices']['origin_feat'] = ['feat/magic-initiate']
    instance = deepcopy(value['feats'][0])
    instance['choices']['spell_list'] = ['cleric']
    rules = guide.creation['feats']['feat/magic-initiate']['spells_by_list']['cleric']
    instance['spells'] = {key: rule['options'][:rule['count']] for key, rule in rules.items()}
    value['feats'][1] = instance
    assert len(guide.finalize(value)['feats']) == 2
    value['feats'][1] = deepcopy(value['feats'][0])
    reject(creation_snapshot, value, 'origin')
    value = valid_choices(creation_snapshot, species='elf')
    value['species_choices']['lineage'] = ['wood_elf']
    assert guide.finalize(value)['species_grants']['lineage']['speed_ft'] == 35
    value = valid_choices(creation_snapshot, species='tiefling')
    value['species_choices']['legacy'] = ['chthonic']
    assert guide.finalize(value)['species_resistance'] == 'necrotic'
    value = valid_choices(creation_snapshot, 'warlock')
    value['class_choices']['invocation'] = ['pact_of_the_chain']
    assert guide.finalize(value)['class_granted_spells'] == ['spell/find-familiar']
