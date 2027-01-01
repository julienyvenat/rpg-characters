"""A rules sheet built from the `character_creation` facet of an edition's rules module (CDC Systèmes de règles
multiples, SR-1 et SR-3 ; YVE-505, Starfinder 2e).

The 5e sheet keeps its own pinned catalogue (`DndAdapter`, `ProgressionAdapter`). Any other edition whose module
provides `character_creation` gets a level 1 sheet computed here from the facet alone: attribute modifiers, proficiency
ranks, Perception, saves, Hit Points, Armor Class, Speed, skills and initiative (= the statistic the facet names). An
option whose effect the module does not compute lists what it touches (`affects`): those values stay unavailable
(`None`, with the reason in `unavailable`), never guessed. The 5e mechanics (state, rolls, level up) refuse such a sheet.
"""
from pydantic import Field, model_validator

from .character import MODULE_ADAPTER, StrictModel, module_sheet  # noqa: F401  (re-exported)

REF = r'^{}/[a-z0-9]+(?:[-_][a-z0-9]+)*$'
ATTRIBUTE = r'^[a-z]{2,8}$'
SKILL = r'^[a-z0-9]+(?:[_-][a-z0-9]+)*$'
UNCOMPUTED = 'uncomputed_effect'
STATISTICS = ('perception', 'saves', 'hp', 'ac', 'speed', 'skills')


class SkillChoice(ValueError):
    """The skills chosen are not `count` distinct skills outside `trained`."""
    def __init__(self, count, trained):
        super().__init__('Invalid skills')
        self.count, self.trained = count, trained


class ModuleChoices(StrictModel):
    """Level 1 choices, by the identifiers of the facet; checked against it by `build`."""
    ancestry_ref: str = Field(pattern=REF.format('ancestry'), max_length=128)
    heritage_ref: str = Field(pattern=REF.format('heritage'), max_length=128)
    background_ref: str = Field(pattern=REF.format('background'), max_length=128)
    class_ref: str = Field(pattern=REF.format('class'), max_length=128)
    class_options: dict[str, str] = Field(default_factory=dict, max_length=8)
    ancestry_boosts: list[str] = Field(default_factory=list, max_length=6)
    background_boosts: list[str] = Field(default_factory=list, max_length=6)
    key_attribute: str = Field(pattern=ATTRIBUTE)
    free_boosts: list[str] = Field(default_factory=list, max_length=6)
    skills: list[str] = Field(default_factory=list, max_length=20)
    ancestry_feat: str = Field(pattern=REF.format('feat'), max_length=128)
    class_feat: str = Field(pattern=REF.format('feat'), max_length=128)
    armor_ref: str | None = Field(default=None, pattern=REF.format('armor'), max_length=128)
    weapons: list[str] = Field(default_factory=list, max_length=10)

    @model_validator(mode='after')
    def bounded(self):
        import re
        if any(not re.fullmatch(r'[A-Za-z0-9]{1,40}', key) or not re.fullmatch(REF.format('feature'), value)
               for key, value in self.class_options.items()):
            raise ValueError('Invalid class option')
        for values, pattern in ((self.ancestry_boosts + self.background_boosts + self.free_boosts, ATTRIBUTE),
                                (self.skills, SKILL), (self.weapons, REF.format('weapon'))):
            if any(not re.fullmatch(pattern, value) for value in values):
                raise ValueError('Invalid choice')
        if len(set(self.skills)) != len(self.skills) or len(set(self.weapons)) != len(self.weapons):
            raise ValueError('Duplicate choice')
        return self


def _entry(creation, group, ref):
    found = creation.get(group, {}).get(ref) if isinstance(creation.get(group), dict) else None
    if not isinstance(found, dict):
        raise ValueError('Unknown reference')
    return found


def _boosts(groups, chosen):
    """One distinct attribute from each group, in order."""
    if len(chosen) != len(groups) or len(set(chosen)) != len(chosen):
        raise ValueError('Invalid boosts')
    for attribute, group in zip(chosen, groups):
        if attribute not in group:
            raise ValueError('Invalid boosts')
    return chosen


def _walk(creation, refs, seen):
    """Entries granted by `refs` (features and feats), each once, granted ones included. A granted entry outside the
    facet's groups (an action, say) is only named: rpg-rules already counts its effects in the entry granting it."""
    out = []
    for ref in refs:
        if ref in seen:
            continue
        seen.add(ref)
        group = 'features' if ref.startswith('feature/') else 'feats'
        entry = (creation.get(group) or {}).get(ref)
        if not isinstance(entry, dict):
            if ref not in (creation.get('names') or {}):
                raise ValueError('Unknown reference')
            entry = {}
        out.append((ref, entry))
        out.extend(_walk(creation, entry.get('grants') or [], seen))
    return out


def build(choices, creation, abilities_skills, *, module, license, attribution, names=None):
    """(data, derived) of a level 1 sheet. `creation` and `abilities_skills` are the `data` of both facets, `module` the
    module identity of the facet reply (`id`, `version`, `sha256`). ValueError when a choice is not allowed."""
    value = ModuleChoices.model_validate(choices)
    if creation.get('level') != 1:
        raise ValueError('Unsupported creation level')
    attributes = list(abilities_skills.get('abilities') or [])
    skill_list = {item['id']: item['ability'] for item in abilities_skills.get('skills') or []}
    rules = creation['attributes']
    ranks = {rank['rank']: rank for rank in creation['ranks']}
    level = creation['level']
    ancestry = _entry(creation, 'ancestries', value.ancestry_ref)
    heritage = _entry(creation, 'heritages', value.heritage_ref)
    background = _entry(creation, 'backgrounds', value.background_ref)
    cls = _entry(creation, 'classes', value.class_ref)
    if heritage.get('ancestry') != value.ancestry_ref or value.heritage_ref not in ancestry.get('heritages', []):
        raise ValueError('Heritage of another ancestry')

    scores = {attribute: rules['start'] for attribute in attributes}
    flaws = []
    for group in ancestry.get('flaws') or []:
        if len(group) != 1:
            raise ValueError('Unsupported flaw choice')
        flaws.append(group[0])
    if value.key_attribute not in cls['key_attributes']:
        raise ValueError('Invalid key attribute')
    if len(value.free_boosts) != rules['free_boosts'] or len(set(value.free_boosts)) != len(value.free_boosts):
        raise ValueError('Invalid boosts')
    boosts = (_boosts(ancestry['boosts'], value.ancestry_boosts) + _boosts(background['boosts'], value.background_boosts)
              + [value.key_attribute] + value.free_boosts)
    for attribute in boosts + flaws:
        if attribute not in scores:
            raise ValueError('Invalid boosts')
    for attribute in boosts:
        scores[attribute] += rules['boost']
    for attribute in flaws:
        scores[attribute] += rules['flaw']
    if any(score > rules['max'] for score in scores.values()):
        raise ValueError('Attribute above the maximum')

    options = cls.get('options') or {}
    if set(value.class_options) != set(options) or any(
            value.class_options[key] not in options[key]['options'] for key in options):
        raise ValueError('Invalid class option')
    if value.ancestry_feat not in ancestry.get('feats', []) or value.class_feat not in cls.get('feats', []):
        raise ValueError('Invalid feat')
    entries = [(value.heritage_ref, heritage)] + _walk(creation, [*heritage.get('grants', []), *cls.get('features', []),
                                                                   *value.class_options.values(), *background.get('feats', []),
                                                                   value.ancestry_feat, value.class_feat], {value.heritage_ref})
    affects = set(ancestry.get('affects') or []) | set(background.get('affects') or []) | set(cls.get('affects') or [])
    for _, entry in entries:
        affects |= set(entry.get('affects') or [])

    # Skills: class and background training, option effects, then the player's own choices (PF2e: a skill trained twice
    # gives one more choice).
    rank = {skill: 0 for skill in skill_list}
    sources = [set(cls['skills'].get('trained') or []), set(background.get('skills') or [])]
    for _, entry in entries:
        for effect in entry.get('effects') or []:
            if effect.get('skill') in rank:
                rank[effect['skill']] = max(rank[effect['skill']], effect['rank'])
                sources.append({effect['skill']})
    for skill in set().union(*sources):
        if skill not in rank:
            raise ValueError('Unknown skill')
        rank[skill] = max(rank[skill], 1)
    trained = set().union(*sources)
    extra = cls['skills'].get('additional', 0) + sum(len(source) for source in sources) - len(trained)
    extra += scores[creation['skills']['additional_attribute']]
    if (len(value.skills) != max(0, extra) or any(skill not in rank or skill in trained for skill in value.skills)):
        raise SkillChoice(max(0, extra), trained)
    for skill in value.skills:
        rank[skill] = max(rank[skill], 1)
    for ref in (value.ancestry_feat, value.class_feat):
        for prerequisite in _entry(creation, 'feats', ref).get('prerequisites') or []:
            if set(prerequisite) != {'any_trained'} or not any(rank.get(s, 0) >= 1 for s in prerequisite['any_trained']):
                raise ValueError('Feat prerequisite')

    armor = _entry(creation, 'armor', value.armor_ref) if value.armor_ref else None
    for ref in value.weapons:
        _entry(creation, 'weapons', ref)

    def bonus(proficiency):
        row = ranks[proficiency]
        return row['bonus'] + (level if row['adds_level'] and proficiency > 0 else 0)

    statistics = creation['statistics']
    perception = scores[statistics['perception']['attribute']] + bonus(cls['perception'])
    saves = {save: scores[attribute] + bonus(cls['saves'][save]) for save, attribute in statistics['saves'].items()}
    hp = ancestry['hp'] + cls['hp'] + scores[statistics['hit_points']['attribute']]
    ac_rules = statistics['armor_class']
    dexterity = scores[ac_rules['attribute']]
    if armor:
        dexterity = min(dexterity, armor['dex_cap'])
    ac = ac_rules['base'] + dexterity + (armor['ac_bonus'] if armor else 0) + bonus(
        cls['defenses'][armor['category'] if armor else 'unarmored'])
    speed = ancestry['speed']
    armor_rules = creation['armor_rules']
    # An armour without a Strength value never relieves its penalties.
    strong = bool(armor) and armor.get('strength') is not None and scores['str'] >= armor['strength']
    if armor and armor['speed_penalty']:
        relief = armor_rules['strength_reduces_speed_penalty_ft'] if strong else 0
        speed += min(0, armor['speed_penalty'] + relief)
    penalty = {}
    if armor and not strong:
        if 'check_penalty' not in armor or 'check_penalty_attributes' not in armor_rules:
            affects.add('skills')  # the module does not say: no skill value is offered as computed
        elif armor['check_penalty']:
            exempt = set(armor_rules.get('flexible_exempt_skills') or []) if armor.get('flexible') else set()
            penalty = {skill: armor['check_penalty'] for skill, attribute in skill_list.items()
                       if attribute in armor_rules['check_penalty_attributes'] and skill not in exempt}
    skills = {skill: {'rank': rank[skill], 'bonus': scores[attribute] + bonus(rank[skill]) + penalty.get(skill, 0)}
              for skill, attribute in skill_list.items()}

    unavailable = {}
    for statistic in STATISTICS:
        if '*' in affects or statistic in affects:
            unavailable[statistic] = UNCOMPUTED
    initiative_from = statistics['initiative']['statistic']
    derived = {
        'level': level,
        'attributes': scores,
        'perception': None if 'perception' in unavailable else perception,
        'perception_rank': cls['perception'],
        'saves': None if 'saves' in unavailable else saves,
        'save_ranks': dict(cls['saves']),
        'hp_max': None if 'hp' in unavailable else hp,
        'armor_class': None if 'ac' in unavailable else ac,
        'speed_ft': None if 'speed' in unavailable else speed,
        'skills': None if 'skills' in unavailable else skills,
        'skill_ranks': rank,
        'lore': [{'name': name, 'rank': 1, 'bonus': scores[creation['skills']['additional_attribute']] + bonus(1)}
                 for name in background.get('lore') or []],
        'initiative': None if initiative_from in unavailable else perception,
        'features': [ref for ref, _ in entries if ref.startswith('feature/')],
        'feats': [ref for ref, _ in entries if ref.startswith('feat/')],
        'unavailable': unavailable,
        'validation': {'complete_character_creation': False, 'scope': 'level_1_from_rules_module'},
        'provenance': {'edition_id': module['id'], 'module_version': module['version'], 'module_sha256': module['sha256'],
                       'license': license, 'attribution': attribute_text(attribution)},
    }
    if names is not None:
        derived['names'] = {ref: names[ref] for ref in sorted(_refs(value, derived)) if isinstance(names.get(ref), str)}
    return {'module_choices': value.model_dump()}, derived


def attribute_text(value):
    return value if isinstance(value, str) else ''


def _refs(value, derived):
    return {value.ancestry_ref, value.heritage_ref, value.background_ref, value.class_ref, *value.class_options.values(),
            value.ancestry_feat, value.class_feat, *([value.armor_ref] if value.armor_ref else []), *value.weapons,
            *derived['features'], *derived['feats']}


def combat(character):
    """The `combat` block of a module sheet, in the format the table reads (schema 1): initiative and walking speed from
    the sheet, unavailable when an uncomputed effect touches them; licence and attribution of the module."""
    derived, data = character.derived, character.data['module_choices']
    provenance = derived['provenance']
    value = {
        'schema_version': '1', 'initiative_bonus': derived.get('initiative'), 'walk_speed_ft': derived.get('speed_ft'),
        'armor_class': derived.get('armor_class'),
        'unavailable': {'initiative_bonus': None, 'walk_speed_ft': None, 'armor_class': None},
        'edition_id': character.edition_id, 'character_version': character.version,
        'catalog': {'version': provenance['module_version'], 'sha256': provenance['module_sha256'], 'source_hashes': {}},
        'capabilities': {'scope': 'effective_passive_parameters_within_reviewed_coverage', 'class_levels': {
            data['class_ref']: [derived['level']]}, 'multiclass': False, 'subclass_effects': False,
            'active_spell_item_effects': False, 'conditions': False, 'initiative_roll': False,
            'initiative_advantage': False, 'movement_budget': False},
        'sources': {'references': [{'ref': ref, 'page': None} for ref in (data['ancestry_ref'], data['class_ref'])],
                    'rules': [], 'license': provenance['license'], 'attribution': provenance['attribution']},
    }
    for field in ('initiative_bonus', 'walk_speed_ft', 'armor_class'):
        if value[field] is None:
            value['unavailable'][field] = UNCOMPUTED
    return value


def skill_choice(choices, creation, abilities_skills):
    """(number of skills to choose, skills already trained) for `choices`, whatever skills they hold; None when other
    choices are not allowed yet."""
    probe = dict(choices, skills=[])
    try:
        _, derived = build(probe, creation, abilities_skills, module={'id': '', 'version': '', 'sha256': ''},
                           license='', attribution='')
    except SkillChoice as error:
        return error.count, set(error.trained)
    except ValueError:
        return None
    return 0, {skill for skill, rank in derived['skill_ranks'].items() if rank}


def default_choices(creation, abilities_skills, *, class_ref, ancestry_ref, background_ref, heritage_ref=None):
    """Choices of a ready-made character (R-5) from a class / ancestry / background profile: the first allowed options
    in the facet's order, preferring those the module computes, boosts to the key attribute first."""
    ancestry = _entry(creation, 'ancestries', ancestry_ref)
    background = _entry(creation, 'backgrounds', background_ref)
    cls = _entry(creation, 'classes', class_ref)
    attributes = list(abilities_skills['abilities'])
    key = cls['key_attributes'][0]
    preferred = [key] + [a for a in ('con', 'dex', 'wis', 'str', 'int', 'cha') if a != key and a in attributes]

    def computed(group, refs):
        refs = list(refs)
        return next((ref for ref in refs if not creation[group][ref].get('affects')
                     and not creation[group][ref].get('prerequisites')), refs[0])

    def pick(groups):
        chosen = []
        for group in groups:
            chosen.append(next(a for a in preferred + list(group) if a in group and a not in chosen))
        return chosen

    heritage = heritage_ref or computed('heritages', ancestry['heritages'])
    value = {'ancestry_ref': ancestry_ref, 'heritage_ref': heritage, 'background_ref': background_ref,
             'class_ref': class_ref, 'key_attribute': key,
             'class_options': {name: computed('features', option['options']) for name, option in (cls.get('options') or {}).items()},
             'ancestry_boosts': pick(ancestry['boosts']), 'background_boosts': pick(background['boosts']),
             'free_boosts': preferred[:creation['attributes']['free_boosts']],
             'ancestry_feat': computed('feats', ancestry['feats']), 'class_feat': computed('feats', cls['feats']),
             'skills': []}
    try:
        build(value, creation, abilities_skills, module={'id': '', 'version': '', 'sha256': ''}, license='', attribution='')
    except SkillChoice as error:  # the number of skills to choose follows from everything else
        value['skills'] = [item['id'] for item in abilities_skills['skills'] if item['id'] not in error.trained][:error.count]
    return value
