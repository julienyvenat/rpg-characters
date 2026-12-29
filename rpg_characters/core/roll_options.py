"""Rolls a sheet offers in one gesture (CDC Jets en un clic, lot 1, JU-1).

Checks reuse `check_bonuses`. Attacks are the weapons of the inventory and the spell
attack of each spellcasting class; their bonus starts from the ability check bonus of
`checks.py` (ability modifier, exhaustion, unsupported effects) and adds what the pinned
catalogue grants: proficiency of the starting class (same reading as saving throws),
the ranged bonus of a fighting style feat, the spell attack base. The table sends that
bonus to rpg-rules as the roller's `modifier`; the engine resolves the roll. Each check carries its `label` from the
rules module of the edition, in the language asked (None without a module: the table then names it itself).
"""
from .checks import check_bonus, check_bonuses
from .mechanics import validate_snapshot
from .rules_context import _item
from .rules_module import check_label


def roll_options(character, snapshot, module=None):
    envelope = validate_snapshot(snapshot, character.edition_id, snapshot.get('lang', 'en'),
                                 version=character.adapter_version)
    catalog = envelope['data']
    rules, entities = catalog['mechanics']['rules'], catalog['mechanics']['entities']
    checks = check_bonuses(character, snapshot)['items']
    value = {'character_id': character.id, 'character_version': character.version,
             'checks': [{key: check.get(key) for key in ('check', 'ability', 'bonus', 'unavailable')}
                        | {'label': check_label(module, check['check'])} for check in checks],
             'attacks': [], 'catalog': {key: catalog[key] for key in ('version', 'sha256')},
             'license': envelope['license'], 'attribution': envelope['attribution']}
    progression = character.data.get('progression')
    if progression is None:
        return value
    bonus = {name: check_bonus(character, snapshot, 'ability/' + name, envelope=envelope) for name in rules['abilities']}
    modifier = {name: rules['ability_modifiers'].get(str(score)) for name, score in progression['abilities'].items()}
    proficiency = rules['proficiency_by_level'][str(len(progression['class_levels']))]
    trained = entities[progression['class_levels'][0]]['data'].get('weapon_proficiencies', [])
    styles = {ref for cls in progression['classes'].values()
              for choices in ('choices', 'additional', 'subclass_choices')
              for ref in cls.get(choices, {}).get('fighting_style', [])}
    ranged_bonus = sum(rules['feat_effects'].get(ref, {}).get('ranged_weapon_attack_bonus', 0) for ref in styles)
    for slot in (character.state or {}).get('inventory', []):
        item = _item(slot, entities)
        weapon = (entities.get(item.get('ref'), {}).get('data') or {})
        if weapon.get('category') != 'weapon':
            continue
        properties = {prop['key']: prop for prop in weapon.get('properties') or []}
        ranged = weapon.get('weapon_type') == 'ranged'
        choices = ['dexterity'] if ranged else ['strength', 'dexterity'] if 'finesse' in properties else ['strength']
        ability = max(choices, key=lambda name: modifier[name] or 0)
        name = item['name'] if slot['ref'].startswith('codex:') else catalog['labels'].get(item['ref'], item['name'])
        attack = {'id': 'weapon:' + item['id'], 'kind': 'weapon', 'ref': item['ref'], 'name': name,
                  'equipped': bool(slot.get('equipped')), 'weapon_type': weapon.get('weapon_type'), 'ability': ability,
                  'range': next((prop['range'] for prop in properties.values() if prop.get('range')), None),
                  'attack_bonus': None, 'damage': None,
                  # Weapon training gained by multiclassing is not modelled: no approximate bonus.
                  'unavailable': bonus[ability]['unavailable'] or ('unsupported_multiclass_weapon_training'
                                                                   if len(progression['classes']) > 1 else None)}
        if attack['unavailable'] is None:
            attack['attack_bonus'] = (bonus[ability]['bonus'] + (proficiency if weapon.get('weapon_category') in trained else 0)
                                      + (ranged_bonus if ranged else 0))
            attack['damage'] = [{'dice': weapon['damage']['dice'], 'bonus': modifier[ability], 'damage_type': weapon['damage']['type']}]
        value['attacks'].append(attack)
    spellcasting = rules.get('spellcasting') or {}
    for ref in sorted(progression['classes']):
        ability = spellcasting.get('class_ability', {}).get(ref.removeprefix('class/'))
        if ability is None:
            continue
        attack = {'id': 'spell_attack:' + ref, 'kind': 'spell', 'class': ref, 'ability': ability,
                  'attack_bonus': None, 'unavailable': bonus[ability]['unavailable']}
        if attack['unavailable'] is None:
            attack['attack_bonus'] = spellcasting['attack_base'] + proficiency + bonus[ability]['bonus']
        value['attacks'].append(attack)
    return value
