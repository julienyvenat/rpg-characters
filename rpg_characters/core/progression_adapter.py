"""Version-pinned level choices; mechanics are data, never interpreted prose."""
from copy import deepcopy

from .creation import CreationGuide, CreationValidationError
from .mechanics import PROGRESSION_VERSION, GAME_VERSION, validate_snapshot
from .rules import RulesError
from .progression import progression_summary
from .progression_transition import progression_initial_state, validate_level_transition


class _ArchivedRolls:
    """Only used for revalidating a stored revision, never a player's request."""
    def __init__(self, rolls):
        self.rolls = rolls

    def resolve(self, roll_id, owner, catalog):
        return self.rolls.resolve_archived(roll_id, owner, catalog)


class ProgressionAdapter:
    def __init__(self, snapshot, *, rolls, owner, version=PROGRESSION_VERSION):
        if version not in (PROGRESSION_VERSION, GAME_VERSION):
            raise RulesError('unsupported_mechanics')
        self.snapshot = validate_snapshot(snapshot, lang=snapshot.get('lang', 'en'), version=version)
        self.catalog = self.snapshot['data']
        self.rules = self.catalog['mechanics']['rules']
        self.entities = self.catalog['mechanics']['entities']
        self.rolls = rolls
        self.owner = owner
        for capability in ('multiclass_progression_tables', 'progression_choice_domains', 'progression_transitions'):
            if self.catalog['capabilities'].get(capability) is not True:
                raise RulesError('unsupported_mechanics')

    def _summary(self, state):
        summary = deepcopy(state['summary']) if 'summary' in state else progression_summary(self.rules['progression'], state['class_levels'], state['abilities'],
                                      subclasses=state['subclasses'],
                                      species_hp_per_level=self.rules['species_effects'].get(state['species_ref'], {}).get('hp_per_level', 0))
        summary['validation'].update(progression_choices_validated=True, combat_effects_validated=False,
                                     complete_character_creation=False, scope='srd_level_progression')
        summary['provenance'] = {key: deepcopy(self.catalog[key]) for key in
                                 ('edition_id', 'version', 'sha256', 'source_hashes')}
        return summary

    def create(self, choices):
        creation = CreationGuide(self.snapshot, self.snapshot['lang'], rolls=self.rolls, owner=self.owner).finalize(choices)
        state = progression_initial_state(self.rules, creation)
        state['summary'] = self._summary(state)
        return {'creation': creation, 'steps': [], 'progression': state}, state['summary']

    def rebuild(self, data):
        """Revalidate stored origin and every accepted step, including roll provenance."""
        if not isinstance(data, dict) or set(data) != {'creation', 'steps', 'progression'}:
            raise ValueError('Invalid progression revision')
        origin = data['creation']
        if not isinstance(origin, dict) or not isinstance(data['steps'], list) or len(data['steps']) > 19:
            raise ValueError('Invalid progression revision')
        provenance = origin.get('provenance', {})
        for key in ('edition_id', 'version', 'sha256', 'source_hashes'):
            if provenance.get(key) != self.catalog[key]:
                raise ValueError('Wrong creation provenance')
        guide = CreationGuide(self.snapshot, self.snapshot['lang'], rolls=_ArchivedRolls(self.rolls), owner=self.owner)
        creation = guide.finalize(origin.get('choices'))
        # Attribution text can differ between language projections; the immutable
        # original attribution remains attached to the historical creation.
        creation['provenance'] = deepcopy(provenance)
        if creation != origin:
            raise ValueError('Invalid creation revision')
        state = progression_initial_state(self.rules, creation)
        for step in data['steps']:
            state = validate_level_transition(self.rules, self.entities, state, step)
        state['summary'] = self._summary(state)
        if state != data['progression']:
            raise ValueError('Invalid progression revision')
        return deepcopy(data), state['summary']

    def history(self, data):
        """Creation then each accepted level step, reproducing ``data`` (continuation in a new campaign)."""
        trusted, derived = self.rebuild(data)
        state = progression_initial_state(self.rules, deepcopy(trusted['creation']))
        state['summary'] = self._summary(state)
        chain = [self.rebuild({'creation': deepcopy(trusted['creation']), 'steps': [], 'progression': state})]
        for step in trusted['steps']:
            chain.append(self.advance(chain[-1][0], step))
        if chain[-1] != (trusted, derived):
            raise ValueError('Invalid progression history')
        return chain

    def advance(self, data, change):
        trusted, _ = self.rebuild(data)
        try:
            state = validate_level_transition(self.rules, self.entities, trusted['progression'], change)
        except (ValueError, KeyError, TypeError, IndexError):
            lang = self.snapshot['lang']
            raise CreationValidationError([{
                'code': 'invalid_progression', 'path': 'change',
                'message': 'Invalid level choices or prerequisites.' if lang == 'en' else
                           'Choix de niveau ou prérequis invalides.',
            }]) from None
        state['summary'] = self._summary(state)
        trusted['steps'].append(deepcopy(change))
        trusted['progression'] = state
        return trusted, state['summary']
