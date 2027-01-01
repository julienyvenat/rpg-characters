"""Read-only, conservative combat parameters from the adopted mechanics snapshot.

The allowlists describe reviewed adapter coverage, not numeric game rules. Every
numeric rule comes from the pinned catalogue. Unknown effects fail closed.
"""
from copy import deepcopy
from math import isfinite

from .mechanics import validate_snapshot

# Deliberately narrow first release: no passive class/subclass combat engine.
# Level 1 of every SRD class: none of their level 1 features changes initiative or walking speed (Unarmored Movement
# comes at monk 2, Jack of All Trades at bard 2, Fast Movement at barbarian 5), so a new sheet shows both (YVE-537).
CLASS_COVERAGE = {'class/' + name: [1] for name in ('barbarian', 'bard', 'cleric', 'druid', 'monk', 'paladin', 'ranger',
                                                    'rogue', 'sorcerer', 'warlock')}
CLASS_COVERAGE.update({'class/fighter': [1, 2], 'class/wizard': [1, 2]})
ORIGIN_FEATS = {'feat/alert', 'feat/skilled', 'feat/tough', 'feat/savage-attacker',
                'feat/magic-initiate', 'feat/musician', 'feat/healer', 'feat/lucky',
                'feat/tavern-brawler', 'feat/crafter'}


def combat_snapshot(character, snapshot, *, validated=False):
    """``validated``: the caller already passed this very snapshot through ``validate_snapshot`` for the sheet's edition and
    version (a listing shares one between its sheets). The snapshot is only read, never changed."""
    envelope = snapshot if validated else validate_snapshot(
        snapshot, character.edition_id, snapshot.get('lang', 'en'), version=character.adapter_version)
    catalog = envelope['data']
    if catalog['sha256'] != character.mechanics_sha256:
        raise ValueError('Wrong adopted combat catalogue')
    rules, entities = catalog['mechanics']['rules'], catalog['mechanics']['entities']
    value = {
        'schema_version': '1', 'initiative_bonus': None, 'walk_speed_ft': None, 'armor_class': None,
        'unavailable': {'initiative_bonus': None, 'walk_speed_ft': None, 'armor_class': None},
        'edition_id': character.edition_id, 'character_version': character.version,
        'catalog': {key: deepcopy(catalog[key]) for key in ('version', 'sha256', 'source_hashes')},
        'capabilities': {
            'scope': 'effective_passive_parameters_within_reviewed_coverage',
            'class_levels': deepcopy(CLASS_COVERAGE), 'multiclass': False,
            'subclass_effects': False, 'active_spell_item_effects': False,
            'conditions': False, 'exhaustion': 'game_state' in rules,
            'initiative_roll': False, 'initiative_advantage': False,
            'movement_budget': False,
        },
        'sources': {'references': [], 'rules': [], 'license': envelope['license'],
                    'attribution': envelope['attribution']},
    }

    def unavailable(code, fields=('initiative_bonus', 'walk_speed_ft')):
        for field in fields:
            value[field] = None
            value['unavailable'][field] = code

    def reference(ref):
        if ref not in entities:
            raise ValueError('Missing combat reference')
        value['sources']['references'].append({'ref': ref, 'page': catalog['pages'].get(ref)})

    data = character.data
    if 'progression' not in data or 'creation' not in data:
        unavailable('unsupported_character_adapter', ('initiative_bonus', 'walk_speed_ft', 'armor_class'))
        return value
    progression, origin = data['progression'], data['creation']
    # Armour class (YVE-325) rides along so a sheet, the party panel and the table show it (YVE-537).
    from .armor import armor_class
    value['armor_class'], value['unavailable']['armor_class'] = armor_class(progression, character.state, rules, entities)
    classes = progression['classes']
    species_ref = progression['species_ref']
    reference(species_ref)
    for ref in classes:
        reference(ref)
    if (len(classes) != 1 or progression.get('subclasses') or any(
            progression['class_levels'].count(ref) not in CLASS_COVERAGE.get(ref, []) for ref in classes)):
        unavailable('unsupported_class_effects')
        return value
    feats = list(progression['feats'])
    for cls in classes.values():
        feats.extend(cls.get('invocation_feats', []))
        for choices in ('choices', 'additional', 'subclass_choices'):
            feats.extend({'ref': ref} for ref in cls.get(choices, {}).get('fighting_style', []))
    feat_refs = {feat['ref'] for feat in feats}
    for ref in sorted(feat_refs):
        reference(ref)
    if not feat_refs <= ORIGIN_FEATS | set(rules['feat_effects']):
        unavailable('unsupported_feat_effects')
        return value
    dex = progression['abilities']['dexterity']
    modifier = rules['ability_modifiers'].get(str(dex))
    total_level = len(progression['class_levels'])
    proficiency = rules['proficiency_by_level'].get(str(total_level))
    if type(modifier) is not int or type(proficiency) is not int:
        unavailable('missing_initiative_rule', ('initiative_bonus',))
    else:
        value['initiative_bonus'] = modifier
        value['sources']['rules'].append('rules.ability_modifiers')
        if 'feat/alert' in feat_refs:
            if rules['feat_effects'].get('feat/alert', {}).get('initiative_proficiency') is not True:
                unavailable('missing_alert_rule', ('initiative_bonus',))
            else:
                value['initiative_bonus'] += proficiency
                value['sources']['rules'].extend(['rules.feat_effects.feat/alert', 'rules.proficiency_by_level'])
    species = entities[species_ref]['data']
    speed = species.get('speed')
    value['sources']['rules'].append('entities.' + species_ref + '.data.speed')
    selected = origin['choices']['species_choices']
    for key, grants in rules['creation']['species'][species_ref].get('choice_grants', {}).items():
        for option in selected.get(key, []):
            if 'speed_ft' in grants.get(option, {}):
                speed = grants[option]['speed_ft']
                value['sources']['rules'].append('rules.creation.species.' + species_ref + '.choice_grants.' + key)
    if type(speed) not in (int, float) or not isfinite(speed) or speed < 0:
        unavailable('missing_walk_speed_rule', ('walk_speed_ft',))
    else:
        value['walk_speed_ft'] = speed
    state = character.state
    for slot in state.get('inventory', []):
        item = entities.get(slot['ref'].split('#')[0], {}).get('data', {})
        # Strong enough for the armour: no effect on speed. Below, the catalogue holds no speed penalty rule.
        if (slot.get('equipped') and item.get('armor_category') == 'heavy'
                and progression['abilities']['strength'] < (item.get('strength_requirement') or 0)):
            unavailable('unsupported_armor_movement_effects', ('walk_speed_ft',))
    if state.get('conditions'):
        unavailable('unsupported_condition_effects')
    exhaustion = state.get('exhaustion', 0)
    if exhaustion:
        rule = rules.get('game_state', {}).get('exhaustion')
        if rule is None:
            unavailable('missing_exhaustion_rule')
        elif exhaustion >= rule['death_level']:
            unavailable('character_dead')
        else:
            if value['initiative_bonus'] is not None:
                value['initiative_bonus'] -= exhaustion * rule['d20_penalty_per_level']
            if value['walk_speed_ft'] is not None:
                value['walk_speed_ft'] = max(0, value['walk_speed_ft'] - exhaustion * rule['speed_penalty_feet_per_level'])
            value['sources']['rules'].append('rules.game_state.exhaustion')
    # HP zero implies unconsciousness even if the condition is not separately recorded.
    if state and state.get('hp_current') == 0:
        unavailable('character_incapacitated')
    return value
