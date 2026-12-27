"""Armour class of a progression sheet (YVE-325), from the worn equipment and the pinned catalogue.

The SRD lets a character use one base formula at a time: the worn armour, or the best
unarmoured formula its classes grant. Everything comes from `rules.armor`, the equipment
entries and the effect tables; a value that depends on something the catalogue does not
describe (a worn magic item) is reported as unavailable instead of being approximated.
Temporary effects (Mage Armor, Shield, cover) are not on the sheet and are not counted.
"""


def _feats(progression):
    feats = {feat['ref'] for feat in progression.get('feats', [])}
    for cls in progression.get('classes', {}).values():
        for source in ('choices', 'additional', 'subclass_choices'):
            feats.update(cls.get(source, {}).get('fighting_style', []))
    return feats


def _equipment(slot, entities):
    """Catalogue data of an equipped item, None when its effects are unknown."""
    ref = slot['ref']
    if ref.startswith('codex:item/'):
        ref = (slot.get('codex_item') or {}).get('rules_ref') or ''
    entity = entities.get(ref.removeprefix('rules:').partition('#')[0])
    return entity['data'] if entity and entity['type'] == 'equipment' else None


def _unarmored_modes(progression, rules):
    armor, levels = rules['armor'], progression['class_levels']
    modes = [armor['unarmored']]
    modes.extend(armor[name] for name in sorted({ref.removeprefix('class/') for ref in levels}) if name in armor)
    for cls, subclass in (progression.get('subclasses') or {}).items():
        effect = rules.get('subclass_effects', {}).get(subclass, {})
        if effect.get('armor_mode') and levels.count(cls) >= effect.get('minimum_level', 1):
            modes.append(armor[effect['armor_mode']])
    return modes


def armor_class(progression, state, rules, entities):
    """`(value, None)`, or `(None, reason)` when the sheet cannot tell."""
    if not state:
        return None, 'game_state_not_initialized'
    if 'unarmored' not in rules.get('armor', {}):
        return None, 'missing_armor_rule'
    armor, shield = None, 0
    for slot in state.get('inventory', []):
        if not slot.get('equipped'):
            continue
        item = _equipment(slot, entities)
        if item is None:
            return None, 'unsupported_equipped_item'
        if item.get('category') != 'armor':
            continue
        # The game state accepts one armour and one shield at most.
        if item['armor_category'] == 'shield':
            shield = item['ac']['bonus']
        else:
            armor = item['ac']
    modifiers = {name: rules['ability_modifiers'][str(score)] for name, score in progression['abilities'].items()}
    if armor is None:
        return shield + max(mode['base'] + sum(modifiers[name] for name in mode['abilities'])
                            for mode in _unarmored_modes(progression, rules) if mode['shield'] or not shield), None
    value = armor['base'] + shield
    if armor['add_dex']:
        dexterity = modifiers['dexterity']
        value += dexterity if armor['dex_max'] is None else min(dexterity, armor['dex_max'])
    if 'feat/defense' in _feats(progression):
        value += rules['feat_effects']['feat/defense']['armor_bonus']
    return value, None
