"""Read-only modifier of a named d20 check, computed from the pinned rules catalogue.

Supported: `ability/<name>`, `save/<name>`, `skill/<name>` and `initiative`. Skills use
the reviewed SRD skill table pinned below (published identically by rpg-rules
`/check-rules`); proficiency, expertise, Jack of All Trades and order grants come from
the pinned catalogue. Active effects the adapter does not model (conditions,
subclass/feat bonuses beyond the initiative feat) make the result unavailable instead
of approximate.
"""
import hashlib
import json

from .combat import ORIGIN_FEATS, combat_snapshot
from .mechanics import validate_snapshot

# SRD 5.2.1, "Playing the Game" › Ability Checks › Skills table. Pinned by hash: the
# same table is served by rpg-rules GET /api/v1/editions/{edition}/check-rules.
SKILL_ABILITIES = {
    'acrobatics': 'dexterity', 'animal_handling': 'wisdom', 'arcana': 'intelligence',
    'athletics': 'strength', 'deception': 'charisma', 'history': 'intelligence',
    'insight': 'wisdom', 'intimidation': 'charisma', 'investigation': 'intelligence',
    'medicine': 'wisdom', 'nature': 'intelligence', 'perception': 'wisdom',
    'performance': 'charisma', 'persuasion': 'charisma', 'religion': 'intelligence',
    'sleight_of_hand': 'dexterity', 'stealth': 'dexterity', 'survival': 'wisdom',
}
CHECK_RULES_SHA256 = '2bca84a216f2bbab9963699987da6bd9ed2d15c17e00c59d7a548952c72acb31'


def check_rules_digest(skills=SKILL_ABILITIES):
    raw = json.dumps({'edition_id': 'dnd5e-srd-5.2.1', 'skills': skills}, sort_keys=True,
                     separators=(',', ':'), ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def skill_grants(character, rules):
    """Chosen class options granting a bonus to some skill checks (Thaumaturge, Magician)."""
    creation = character.data.get('creation', {})
    progression = character.data['progression']
    chosen = [(creation.get('class_ref'), creation.get('class_choices', {}))]
    chosen += [(ref, cls.get('choices', {})) for ref, cls in progression['classes'].items()]
    grants = {}
    for ref, choices in chosen:
        options = rules['creation']['classes'].get(ref, {}).get('choice_grants', {})
        for key, picked in (choices or {}).items():
            for option in picked if isinstance(picked, list) else [picked]:
                grant = options.get(key, {}).get(option, {}) if isinstance(option, str) else {}
                if 'skill_check_bonus' in grant:
                    grants[(ref, key, option)] = grant['skill_check_bonus']
    return list(grants.values())


def all_checks(rules):
    return (['ability/' + name for name in rules['abilities']] + ['save/' + name for name in rules['abilities']]
            + ['skill/' + name for name in SKILL_ABILITIES] + ['initiative'])


def check_bonuses(character, snapshot):
    """Every supported check at once, validating the pinned catalogue a single time."""
    envelope = validate_snapshot(snapshot, character.edition_id, snapshot.get('lang', 'en'),
                                 version=character.adapter_version)
    checks = all_checks(envelope['data']['mechanics']['rules'])
    return {'items': [check_bonus(character, snapshot, check, envelope=envelope) for check in checks],
            'total': len(checks), 'character_version': character.version}


def check_bonus(character, snapshot, check, *, envelope=None):
    if envelope is None:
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
    if CHECK_RULES_SHA256 != check_rules_digest():
        return unavailable('unreviewed_check_rules')
    ability = SKILL_ABILITIES.get(name) if kind == 'skill' else name
    if kind not in ('ability', 'save', 'skill') or ability not in rules['abilities']:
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
    modifier = rules['ability_modifiers'].get(str(progression['abilities'][ability]))
    if type(modifier) is not int:
        return unavailable('missing_ability_modifier_rule')
    bonus = modifier
    value['ability'] = ability
    value['sources']['rules'].append('rules.ability_modifiers')
    if kind == 'skill':
        value['sources']['rules'].append('check_rules.skills')
        proficiency = rules['proficiency_by_level'][str(len(progression['class_levels']))]
        if name in progression.get('skill_proficiencies', []):
            bonus += proficiency * (2 if name in progression.get('expertise', []) else 1)
            value['sources']['rules'].append('rules.proficiency_by_level')
        else:
            for ref in set(progression['class_levels']):
                level = rules['class_effects'].get(ref, {}).get('half_untrained_skill_proficiency_level')
                if level is not None and progression['class_levels'].count(ref) >= level:
                    bonus += proficiency // 2
                    value['sources']['rules'].append('rules.class_effects.' + ref)
                    break
        for grant in skill_grants(character, rules):
            if name in grant['skills']:
                extra = rules['ability_modifiers'].get(str(progression['abilities'][grant['ability_modifier']]))
                if type(extra) is not int:
                    return unavailable('missing_ability_modifier_rule')
                bonus += max(grant['minimum'], extra)
                value['sources']['rules'].append('rules.creation.choice_grants')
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
