"""Read-only modifier of a named d20 check, computed from the pinned rules catalogue.

Supported: `ability/<name>`, `save/<name>` and `initiative`. Skills are reported as
unavailable because the catalogue carries no skill-to-ability rule; nothing is guessed.
Active effects the adapter does not model (conditions, subclass/feat bonuses beyond the
initiative feat) make the result unavailable instead of approximate.
"""
from .combat import ORIGIN_FEATS, combat_snapshot
from .mechanics import validate_snapshot


def check_bonus(character, snapshot, check):
    envelope = validate_snapshot(snapshot, character.edition_id, snapshot.get('lang', 'en'),
                                 version=character.adapter_version)
    catalog = envelope['data']
    if catalog['sha256'] != character.mechanics_sha256:
        raise ValueError('Wrong adopted catalogue')
    rules, entities = catalog['mechanics']['rules'], catalog['mechanics']['entities']
    value = {'check': check, 'bonus': None, 'unavailable': None, 'edition_id': character.edition_id,
             'character_version': character.version, 'sources': {'rules': [], 'references': []},
             'catalog': {key: catalog[key] for key in ('version', 'sha256')},
             'license': envelope['license'], 'attribution': envelope['attribution']}

    def unavailable(code):
        value['bonus'], value['unavailable'] = None, code
        return value

    kind, _, name = check.partition('/')
    progression = character.data.get('progression')
    if progression is None:
        return unavailable('unsupported_character_adapter')
    if check == 'initiative':
        combat = combat_snapshot(character, snapshot)
        if combat['initiative_bonus'] is None:
            return unavailable(combat['unavailable']['initiative_bonus'])
        value.update(bonus=combat['initiative_bonus'])
        value['sources'] = {key: combat['sources'][key] for key in ('rules', 'references')}
        return value
    if kind == 'skill':
        return unavailable('missing_skill_ability_rule')
    if kind not in ('ability', 'save') or name not in rules['abilities']:
        return unavailable('unknown_check')
    if character.state.get('conditions'):
        return unavailable('unsupported_condition_effects')
    # Feats may grant save proficiencies or bonuses the adapter does not model (e.g. Resilient).
    feats = [feat['ref'] for feat in progression['feats']]
    for cls in progression['classes'].values():
        feats.extend(cls.get('invocation_feats', []))
        for choices in ('choices', 'additional', 'subclass_choices'):
            feats.extend(cls.get(choices, {}).get('fighting_style', []))
    if not set(feats) <= ORIGIN_FEATS | set(rules['feat_effects']):
        return unavailable('unsupported_feat_effects')
    modifier = rules['ability_modifiers'].get(str(progression['abilities'][name]))
    if type(modifier) is not int:
        return unavailable('missing_ability_modifier_rule')
    bonus = modifier
    value['sources']['rules'].append('rules.ability_modifiers')
    if kind == 'save':
        first = progression['class_levels'][0]
        value['sources']['references'].append(first)
        # Only the starting class grants saving throw proficiency (SRD multiclassing).
        if name in entities[first]['data']['saving_throws']:
            bonus += rules['proficiency_by_level'][str(len(progression['class_levels']))]
            value['sources']['rules'].append('rules.proficiency_by_level')
    exhaustion = character.state.get('exhaustion', 0)
    if exhaustion:
        rule = rules.get('game_state', {}).get('exhaustion')
        if rule is None:
            return unavailable('missing_exhaustion_rule')
        if exhaustion >= rule['death_level']:
            return unavailable('character_dead')
        bonus -= exhaustion * rule['d20_penalty_per_level']
        value['sources']['rules'].append('rules.game_state.exhaustion')
    value['bonus'] = bonus
    return value
