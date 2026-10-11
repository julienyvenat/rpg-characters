"""Creation steps over a verified catalogue; never approve incomplete mechanics."""
from copy import deepcopy
from typing import Annotated, Literal

from pydantic import Field, ValidationError

from .character import ABILITIES, Abilities, StrictModel
from .mechanics import CREATION_VERSION, validate_snapshot
from .creation_selections import (
    validate_selection, validate_abilities, validate_origin_choices,
    validate_class_choices, validate_spell_choices,
    resolve_starting_equipment, purchase_equipment,
)


MESSAGES = {
    'invalid_input': ('Invalid value.', 'Valeur invalide.'),
    'unknown_reference': ('Unknown catalogue reference.', 'Référence inconnue du catalogue.'),
    'invalid_size': ('Choose a size allowed by this species.', 'Choisissez une taille autorisée pour cette espèce.'),
    'invalid_skills': ('Choose the required number of distinct class skills.', 'Choisissez le nombre requis de compétences de classe distinctes.'),
    'invalid_array': ('Assign every score in the standard array once.', 'Attribuez chaque valeur du tableau standard une fois.'),
    'invalid_budget': ('Ability scores exceed the point budget or allowed scores.', 'Les caractéristiques dépassent le budget ou les valeurs autorisées.'),
    'invalid_increases': ('Choose +2/+1 or three +1 increases allowed by the background.', 'Choisissez +2/+1 ou trois augmentations de +1 autorisées par l’historique.'),
    'unsupported_mechanics': ('Required creation mechanics are unavailable.', 'Les règles nécessaires à cette étape de création sont indisponibles.'),
}


class CreationChoices(StrictModel):
    class_ref: str = Field(min_length=1, max_length=128)
    species_ref: str = Field(min_length=1, max_length=128)
    background_ref: str = Field(min_length=1, max_length=128)
    size: Literal['small', 'medium'] = 'medium'
    class_skills: list[str] = Field(max_length=20)
    ability_method: Literal['standard_array', 'point_buy', 'rolled']
    base_abilities: Abilities
    background_increases: dict[str, int] = Field(max_length=6)


class CreationValidationError(ValueError):
    def __init__(self, issues):
        super().__init__('Invalid creation choices')
        self.issues = issues


class LegacyCreationGuide:
    """Pure, level-one validation. No network, persistence, or implicit rolls."""

    def __init__(self, snapshot, lang='en'):
        if lang not in ('en', 'fr'):
            raise ValueError('Unsupported language')
        self.lang = lang
        self.snapshot = validate_snapshot(snapshot, lang=lang)
        self.catalog = self.snapshot['data']
        self.rules = self.catalog['mechanics']['rules']
        self.entities = self.catalog['mechanics']['entities']

    def issue(self, code, path):
        return {'code': code, 'path': path, 'message': MESSAGES[code][self.lang == 'fr']}

    def provenance(self):
        return {key: deepcopy(self.catalog[key]) for key in ('edition_id', 'version', 'sha256', 'source_hashes')} | {
            'license': self.snapshot['license'], 'attribution': self.snapshot['attribution'],
        }

    def options(self):
        def refs(kind):
            fields = {'class': ('skill_proficiencies',), 'species': ('size',),
                      'background': ('ability_scores', 'skill_proficiencies', 'feat', 'tool_proficiency_choice')}
            return [{'ref': ref, 'label': self.catalog['labels'].get(ref),
                     'choices': {key: entity['data'][key] for key in fields[kind]}}
                    for ref, entity in sorted(self.entities.items()) if entity['type'] == kind]

        return {
            'steps': ['class', 'origin', 'abilities', 'equipment', 'spells'],
            'classes': refs('class'), 'species': refs('species'), 'backgrounds': refs('background'),
            'ability_methods': [method for method in ('standard_array', 'point_buy') if method in self.rules],
            'standard_array': self.rules.get('standard_array'), 'point_buy': self.rules.get('point_buy'),
            'complete_character_creation': False,
            'blockers': [self.issue('unsupported_mechanics', path) for path in
                         ('origin.languages', 'abilities.rolled', 'equipment', 'spells', 'finalize')],
            'provenance': self.provenance(),
        }

    def validate_choices(self, value):
        try:
            choices = CreationChoices.model_validate(value)
        except ValidationError as exc:
            # Do not expose input values, exception context, or client-defined keys.
            fields = CreationChoices.model_fields
            issues = [self.issue('invalid_input', str(error['loc'][0])
                                if error['loc'] and error['loc'][0] in fields else 'choices')
                      for error in exc.errors(include_input=False, include_context=False)]
            raise CreationValidationError(issues) from None
        issues = []

        def entity(ref, kind, path):
            found = self.entities.get(ref)
            if not found or found['type'] != kind:
                issues.append(self.issue('unknown_reference', path))
                return None
            return found['data']

        cls = entity(choices.class_ref, 'class', 'class_ref')
        species = entity(choices.species_ref, 'species', 'species_ref')
        background = entity(choices.background_ref, 'background', 'background_ref')
        if species and choices.size not in species['size']:
            issues.append(self.issue('invalid_size', 'size'))
        if cls:
            skills = cls['skill_proficiencies']
            if skills['options'] is None:
                issues.append(self.issue('unsupported_mechanics', 'class_skills'))
            elif (len(choices.class_skills) != skills['choose']
                  or len(set(choices.class_skills)) != len(choices.class_skills)
                  or not set(choices.class_skills) <= set(skills['options'])):
                issues.append(self.issue('invalid_skills', 'class_skills'))
        scores = choices.base_abilities.model_dump()
        if choices.ability_method == 'standard_array':
            if 'standard_array' not in self.rules:
                issues.append(self.issue('unsupported_mechanics', 'base_abilities'))
            elif sorted(scores.values()) != sorted(self.rules['standard_array']):
                issues.append(self.issue('invalid_array', 'base_abilities'))
        elif choices.ability_method == 'point_buy':
            rule = self.rules.get('point_buy')
            if not rule:
                issues.append(self.issue('unsupported_mechanics', 'base_abilities'))
            elif (any(str(score) not in rule['costs'] for score in scores.values())
                  or sum(rule['costs'].get(str(score), 0) for score in scores.values()) > rule['budget']):
                issues.append(self.issue('invalid_budget', 'base_abilities'))
        else:
            issues.append(self.issue('unsupported_mechanics', 'ability_method'))
        increases = choices.background_increases
        if self.catalog['capabilities'].get('background_ability_choices') is not True:
            issues.append(self.issue('unsupported_mechanics', 'background_increases'))
        elif background and (sorted(increases.values()) not in ([1, 2], [1, 1, 1])
                             or not set(increases) <= set(background['ability_scores'])
                             or not set(increases) <= set(ABILITIES)):
            issues.append(self.issue('invalid_increases', 'background_increases'))
        if issues:
            raise CreationValidationError(issues)
        adjusted = {ability: score + increases.get(ability, 0) for ability, score in scores.items()}
        return {
            'abilities': adjusted,
            'class_ref': choices.class_ref, 'species_ref': choices.species_ref,
            'background_ref': choices.background_ref, 'size': choices.size, 'level': 1,
            'class_skills': choices.class_skills,
            'background_skills': background['skill_proficiencies'], 'background_feat': background['feat'],
            'validation': {'complete_character_creation': False, 'scope': 'class_origin_ability_choices'},
            'provenance': self.provenance(),
        }

    def finalize(self, value):
        self.validate_choices(value)
        raise CreationValidationError([self.issue('unsupported_mechanics', 'finalize')])


Identifier = Annotated[str, Field(min_length=1, max_length=128)]
Selection = Annotated[list[Identifier], Field(max_length=40)]
Selections = Annotated[dict[Identifier, Selection], Field(max_length=20)]


class FeatChoices(StrictModel):
    ref: Identifier
    choices: Selections = Field(default_factory=dict)
    spells: Selections = Field(default_factory=dict)


class Purchase(StrictModel):
    ref: Identifier
    units: int = Field(ge=1, le=1000000)


class CompleteCreationChoices(CreationChoices):
    languages: Selection
    species_choices: Selections
    background_choices: Selections
    class_choices: Selections
    feats: list[FeatChoices] = Field(max_length=2)
    spells: Selections
    equipment_alternatives: dict[Identifier, Identifier] = Field(max_length=2)
    equipment_choices: dict[Identifier, Selections] = Field(default_factory=dict, max_length=2)
    purchases: list[Purchase] = Field(default_factory=list, max_length=200)
    roll_id: Identifier | None = None


MESSAGES.update({
    'invalid_choice': ('Choose the allowed distinct options and required count.',
                       'Choisissez les options distinctes autorisées et le nombre requis.'),
    'invalid_origin': ('Origin choices or feats do not match their grants.',
                       'Les choix d’origine ou dons ne correspondent pas aux avantages accordés.'),
    'invalid_spells': ('Spell choices do not match the allowed lists, counts or prerequisites.',
                       'Les sorts ne respectent pas les listes, nombres ou prérequis autorisés.'),
    'invalid_equipment': ('Equipment choices or purchases exceed their options or budget.',
                          'Les équipements ou achats dépassent les options ou le budget autorisés.'),
    'invalid_roll': ('Use an unexpired server roll belonging to this player and catalogue.',
                     'Utilisez un jet serveur valide appartenant à ce joueur et à ce catalogue.'),
})


class CreationGuide(LegacyCreationGuide):
    """Validate SRD single-class level-one choices against a reviewed snapshot.

    This checks creation choices, not execution of combat effects. Network and
    character persistence belong to callers. Rolls require a trusted server store.
    """
    def __init__(self, snapshot, lang='en', *, rolls=None, owner=None):
        super().__init__(snapshot, lang)
        self.creation = self.rules.get('creation')
        self.rolls = rolls
        self.owner = owner
        if self.catalog['version'] == CREATION_VERSION:
            capabilities = ('creation_languages', 'ability_score_generation',
                            'starting_equipment_choices', 'spell_selection_level_one',
                            'origin_choices_level_one', 'class_choices_level_one')
            if (any(self.catalog['capabilities'].get(key) is not True for key in capabilities)
                    or self.creation['scope'] != {'level': 1, 'single_class': True, 'srd_only': True}):
                raise CreationValidationError([self.issue('unsupported_mechanics', 'finalize')])

    def options(self):
        if not self.creation:
            return super().options()
        return {
            'steps': ['class', 'origin', 'abilities', 'equipment', 'spells'],
            'creation': deepcopy(self.creation),
            'standard_array': list(self.rules['standard_array']),
            'point_buy': deepcopy(self.rules['point_buy']),
            'labels': dict(self.catalog['labels']),
            'ability_methods': list(self.creation['abilities']['methods']),
            'scope': dict(self.creation['scope']),
            'complete_character_creation': False,
            'blockers': [], 'provenance': self.provenance(),
        }

    def _tool_ref(self, ref):
        if ref.startswith('equipment/'):
            return ref
        for generic, rule in self.creation['equipment_variants'].items():
            if ref in rule['options']:
                return generic + '#' + ref
        raise ValueError('Unknown tool reference')

    def generate_rolls(self):
        if not self.creation or self.rolls is None or not self.owner:
            raise CreationValidationError([self.issue('unsupported_mechanics', 'ability_method')])
        return self.rolls.generate(self.owner, self.catalog)

    def validate_choices(self, value):
        if not self.creation:
            return super().validate_choices(value)
        try:
            choices = CompleteCreationChoices.model_validate(value)
        except ValidationError as exc:
            fields = CompleteCreationChoices.model_fields
            raise CreationValidationError([
                self.issue('invalid_input', str(error['loc'][0])
                           if error['loc'] and error['loc'][0] in fields else 'choices')
                for error in exc.errors(include_input=False, include_context=False)
            ]) from None
        data = choices.model_dump()
        issues = []

        def check(code, path, operation):
            try:
                return operation()
            except ValueError:
                issues.append(self.issue(code, path))
                return None

        entries = {}
        for kind in ('class', 'species', 'background'):
            ref = data[kind + '_ref']
            entries[kind] = self.creation[{'class': 'classes', 'species': 'species',
                                         'background': 'backgrounds'}[kind]].get(ref)
            if entries[kind] is None:
                issues.append(self.issue('unknown_reference', kind + '_ref'))
        if issues:
            raise CreationValidationError(issues)
        cls, species, background = (entries[key] for key in ('class', 'species', 'background'))
        if choices.size not in species['sizes']:
            issues.append(self.issue('invalid_size', 'size'))
        class_skills = check('invalid_skills', 'class_skills',
                             lambda: validate_selection(cls['skills'], choices.class_skills))
        origin = check('invalid_origin', 'origin', lambda: validate_origin_choices(
            self.creation, choices.species_ref, choices.background_ref,
            choices.species_choices, choices.background_choices, data['feats']))
        languages = check('invalid_choice', 'languages', lambda: validate_selection(
            self.creation['languages']['choose'], choices.languages))
        if issues:
            raise CreationValidationError(issues)
        skills = set(class_skills + origin['background_skills'])
        skills.update(choices.species_choices.get('skill', []))
        skills.update(choices.species_choices.get('keen_senses', []))
        tools = set(origin['background_tools'] + cls.get('granted_tools', []))
        for feat in data['feats']:
            for ref in feat['choices'].get('proficiencies', []):
                (skills if ref in self.creation['skills'] else tools).add(ref)
        tools.update(choices.background_choices.get('tool', []))
        tools.update(choices.class_choices.get('tools', []))
        granted_languages = self.creation['languages']['granted'] + cls.get('granted_languages', []) + languages
        spell_context = {key: selected[0] for key, selected in choices.class_choices.items() if len(selected) == 1}
        spells = check('invalid_spells', 'spells', lambda: validate_spell_choices(
            self.creation, choices.class_ref, choices.spells, class_choices=spell_context))
        origin_prepared = [ref for feat in data['feats'] for group in ('cantrips', 'prepared')
                           for ref in feat['spells'].get(group, [])]
        prepared = origin['granted_spells'] + origin_prepared
        if spells:
            prepared += spells.get('cantrips', []) + spells.get('prepared', []) + spells['always_prepared']
        checked_class = check('invalid_choice', 'class_choices', lambda: validate_class_choices(
            self.creation, choices.class_ref, choices.class_choices,
            skill_proficiencies=skills, prepared=prepared, granted=granted_languages))
        equipment = check('invalid_equipment', 'equipment', lambda: purchase_equipment(
            self.creation,
            resolve_starting_equipment(self.creation, choices.class_ref, choices.background_ref,
                                       choices.equipment_alternatives,
                                       class_choices=choices.class_choices,
                                       background_choices=choices.background_choices,
                                       package_choices=choices.equipment_choices),
            data['purchases']))
        server_rolls = None
        if choices.ability_method == 'rolled':
            if not self.rolls or not choices.roll_id:
                issues.append(self.issue('invalid_roll', 'roll_id'))
            else:
                server_rolls = check('invalid_roll', 'roll_id',
                                    lambda: self.rolls.resolve(choices.roll_id, self.owner, self.catalog))
        elif choices.roll_id is not None:
            issues.append(self.issue('invalid_input', 'roll_id'))
        increases = choices.background_increases
        increase_rule = self.creation['abilities']['background_increases']
        increase_valid = (sorted(increases.values()) in [sorted(pattern) for pattern in increase_rule['patterns']]
                          and set(increases) <= set(background['ability_options'])
                          and all(score + increases.get(key, 0) <= increase_rule['maximum']
                                  for key, score in choices.base_abilities.model_dump().items()))
        abilities = None
        if not increase_valid:
            issues.append(self.issue('invalid_increases', 'background_increases'))
        elif choices.ability_method != 'rolled' or server_rolls is not None:
            code = {'standard_array': 'invalid_array', 'point_buy': 'invalid_budget', 'rolled': 'invalid_roll'}[choices.ability_method]
            abilities = check(code, 'base_abilities', lambda: validate_abilities(
                self.rules, choices.ability_method, choices.base_abilities.model_dump(),
                increases, background, server_rolls=server_rolls))
        if issues:
            raise CreationValidationError(issues)
        class_grants = {}
        for key, variants in cls.get('choice_grants', {}).items():
            if key in checked_class:
                class_grants[key] = variants.get(checked_class[key][0], {})
        species_grants = {}
        for key, variants in species.get('choice_grants', {}).items():
            species_grants[key] = variants[choices.species_choices[key][0]]
        all_languages = sorted(set(granted_languages + checked_class.get('language', [])))
        return deepcopy({
            'abilities': abilities, 'class_ref': choices.class_ref, 'species_ref': choices.species_ref,
            'background_ref': choices.background_ref, 'size': choices.size, 'level': 1,
            'class_skills': class_skills, 'background_skills': origin['background_skills'],
            'background_feat': background['feat']['ref'], 'skill_proficiencies': sorted(skills),
            'tool_proficiencies': sorted({self._tool_ref(ref) for ref in tools}), 'languages': all_languages,
            'feats': data['feats'], 'species_choices': data['species_choices'],
            'background_choices': data['background_choices'], 'class_choices': checked_class,
            'class_grants': class_grants, 'species_grants': species_grants,
            'species_damage_type': species.get('damage_by_ancestry', {}).get(choices.species_choices.get('ancestry', [None])[0]),
            'species_resistance': species.get('resistance_by_legacy', {}).get(choices.species_choices.get('legacy', [None])[0]),
            'class_granted_spells': sorted({ref for grant in class_grants.values() for ref in grant.get('granted_spells', [])}),
            'spells': spells, 'origin_spells': origin['granted_spells'],
            'equipment': equipment,
            'choices': data,
            'validation': {'complete_character_creation': False,
                           'creation_choices_validated': True, 'scope': dict(self.creation['scope']),
                           'combat_effects_validated': False},
            'provenance': self.provenance(),
        })

    def finalize(self, value):
        if not self.creation:
            return super().finalize(value)
        result = self.validate_choices(value)
        result['validation']['finalized'] = True
        return result
