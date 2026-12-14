"""Pure reviewed progression table reads, without approving player choices.

The caller supplies the current effective ability scores. Scores, feat budgets,
spells, and character creation are not validated by this table summary.
"""
from collections import Counter
from copy import deepcopy

ABILITIES = ('strength','dexterity','constitution','intelligence','wisdom','charisma')


def progression_summary(registry, class_levels, abilities, *, subclasses=None, species_hp_per_level=0,
                        hit_point_rolls=None):
    if (not isinstance(class_levels, list) or not 1 <= len(class_levels) <= 20
            or any(not isinstance(ref,str) or ref not in registry['classes'] for ref in class_levels)):
        raise ValueError('Invalid class progression')
    if (not isinstance(abilities, dict) or set(abilities)!=set(ABILITIES)
            or any(type(value) is not int or not 1 <= value <= 30 for value in abilities.values())):
        raise ValueError('Invalid abilities')
    if type(species_hp_per_level) is not int or not 0 <= species_hp_per_level <= 1:
        raise ValueError('Invalid species hit points')
    # Hit Points (SRD level advancement): later levels take the fixed value unless the
    # player rolled the Hit Die; ``hit_point_rolls`` maps a level index to that roll.
    rolls = {} if hit_point_rolls is None else hit_point_rolls
    if (not isinstance(rolls, dict) or any(not isinstance(key, str) or not key.isdigit()
            or not 1 <= int(key) < len(class_levels) or type(value) is not int
            or not 1 <= value <= registry['classes'][class_levels[int(key)]]['hit_die'] for key, value in rolls.items())):
        raise ValueError('Invalid hit point rolls')
    subclasses = {} if subclasses is None else subclasses
    counts = Counter(class_levels)
    if not isinstance(subclasses, dict) or not set(subclasses) <= set(counts):
        raise ValueError('Invalid subclasses')
    if len(counts)>1:
        for ref in counts:
            rule = registry['classes'][ref]['multiclass_prerequisite']
            results = [abilities[ability] >= rule['minimum'] for ability in rule['abilities']]
            if not (all(results) if rule['operator']=='all' else any(results)):
                raise ValueError('Multiclass prerequisite')
    con = (abilities['constitution'] - 10)//2
    hp = 0
    dice = Counter()
    visited = Counter()
    class_data = {}
    multiclass_grants = {}
    for index, ref in enumerate(class_levels):
        cls = registry['classes'][ref]
        die = cls['hit_die']
        dice[str(die)] += 1
        hp += max(registry['hp']['minimum_per_level'], (die if index==0 else rolls.get(str(index), die//2+1)) + con)
        visited[ref] += 1
        if index>0 and visited[ref]==1:
            multiclass_grants[ref] = deepcopy(cls['multiclass_grants'])
    hp += len(class_levels)*species_hp_per_level
    spellcasting = registry['multiclass']['spellcasting']
    casters = []
    caster_level = 0
    pact = None
    attacks = 1
    for ref, level in counts.items():
        cls = registry['classes'][ref]
        row = cls['levels'][str(level)]
        features = [feature for n in range(1,level+1) for feature in cls['levels'][str(n)]['features']]
        subclass_features = []
        if level>=3 and ref not in subclasses:
            raise ValueError('Subclass selection required')
        if ref in subclasses:
            subref = subclasses[ref]
            sub = registry['subclasses'].get(subref)
            if not sub or sub['class_ref']!=ref or level<sub['minimum_class_level']:
                raise ValueError('Invalid subclass')
            subclass_features = [feature for n in range(1,level+1) for feature in sub['features_by_level'][str(n)]]
        for feature, number in (('extra-attack',2),('two-extra-attacks',3),('three-extra-attacks',4)):
            if feature in features: attacks=max(attacks,number)
        class_data[ref] = {'level': level, 'features': features, 'subclass_features': subclass_features,
                           'resources': deepcopy(row['columns']), 'spell_slots': deepcopy(row['spell_slots'])}
        if ref in spellcasting['full_classes']:
            casters.append(ref); caster_level += level
        elif ref in spellcasting['half_classes_round_up']:
            casters.append(ref); caster_level += (level+1)//2
        if ref=='class/warlock':
            pact = {'count': row['columns']['spell_slots'], 'level': row['columns']['slot_level']}
    if len(casters)>=spellcasting['combine_when_at_least_spellcasting_classes']:
        slots = deepcopy(spellcasting['slots_by_caster_level'][str(caster_level)])
    elif casters:
        slots = deepcopy(class_data[casters[0]]['spell_slots'])
        slots += [0]*(9-len(slots))
    else:
        slots = [0]*9
    return {'total_level': len(class_levels), 'proficiency_bonus': 2+(len(class_levels)-1)//4,
            'hit_points': hp, 'hit_dice': dict(dice), 'classes': class_data,
            'multiclass_grants': multiclass_grants, 'spell_slots': slots, 'pact_magic': pact,
            'extra_attack_count': attacks,
            'validation': {'scope': 'progression_table_summary', 'progression_choices_validated': False,
                           'armor_class_requires_choose_one_formula': True}}
