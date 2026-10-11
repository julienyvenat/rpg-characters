"""Creation steps over a verified catalogue; never approve incomplete mechanics."""
from typing import Literal

from pydantic import Field, ValidationError

from .character import ABILITIES, Abilities, StrictModel
from .mechanics import validate_snapshot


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


class CreationGuide:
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
        return {key: self.catalog[key] for key in ('edition_id', 'version', 'sha256', 'source_hashes')} | {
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
