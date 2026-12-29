"""Assistant de montée de niveau (CDC XP et montée de niveau, lot 2 : XP-8, XP-9, XP-10).

Le joueur avance étape par étape (points de vie, sous-classe, aptitudes, don, sorts, récapitulatif).
Ce qu'apporte le niveau, les choix disponibles et leur vérification viennent du moteur de règles
(`level-up/options`, `level-up/check`) : aucune règle n'est codée ici. Les choix sont gardés dans un
brouillon : une montée interrompue reprend où elle en était, plus tard si le joueur le veut. La fiche
n'est modifiée qu'à la fin, en une seule transaction (montée de niveau existante, revalidée localement).

Le dé de vie est lancé par ce service au premier passage sur l'étape, une seule fois : quitter puis
revenir ne relance pas. Le mode (lancer ou moyenne) est le réglage de la campagne ; hors campagne, moyenne.
"""
from datetime import datetime, timezone
import secrets
from uuid import uuid4

from sqlalchemy import Column, JSON
from sqlmodel import SQLModel, Field as SQLField, Session

from .character import Character
from .experience import current_level
from .history import VersionConflict
from .character import TEXT_ADAPTER, text_only

FILTERED = {'fr': "Seuls les choix permis par les règles sont présélectionnés ; vérifie-les avant de continuer.",
            'en': 'Only the choices allowed by the rules are preselected; check them before continuing.'}

ORDER = ('hit_points', 'subclass', 'features', 'feat', 'spells', 'review')


class LevelUpRefused(ValueError):
    """Choix refusés par le moteur de règles ; ``errors`` vient de sa réponse (champ, code, message)."""

    def __init__(self, errors):
        super().__init__('Level-up refused by the rules engine')
        self.errors = errors


class LevelUpDraft(SQLModel, table=True):
    character_id: str = SQLField(primary_key=True, foreign_key='character.id')
    owner_sub: str
    from_level: int
    class_ref: str
    hit_points_method: str  # average | roll
    hit_points_roll: int | None = None
    selections: dict = SQLField(default_factory=dict, sa_column=Column(JSON, nullable=False))
    step: str = 'hit_points'
    operation_id: str
    updated_at: datetime = SQLField(default_factory=lambda: datetime.now(timezone.utc))


class LevelUpAssistant:
    def __init__(self, repository, experience, rules, suggestions=None):
        self.repository, self.experience, self.rules = repository, experience, rules
        self.suggestions = suggestions
        self.engine = repository.engine
        SQLModel.metadata.create_all(self.engine, tables=[LevelUpDraft.__table__])

    # ---- contexte ----
    def _character(self, session, principal, character_id):
        # Seul le joueur propriétaire monte son personnage (appartenance à la campagne revérifiée au hub).
        character = self.repository._owned(session, character_id, principal, 'characters:write')
        if character.adapter_version == TEXT_ADAPTER:
            raise VersionConflict('Text-only sheet', 'text_only_sheet')
        text_only(character)  # a rules-module sheet has no 5e progression either
        if not isinstance(character.data.get('progression'), dict):
            raise VersionConflict('No level progression', 'no_pending_level')
        return character

    def _method(self, character, request_id):
        if character.campaign_ref is None:
            return 'average'
        if not self.experience.character(character, request_id, 'en')['can_level_up']:
            raise VersionConflict('Nothing to level up', 'no_pending_level')
        return self.experience._settings(character.campaign_ref, request_id)['hit_points']

    def _draft(self, session, character, request_id):
        state = character.data['progression']
        level = current_level(character)
        draft = session.get(LevelUpDraft, character.id)
        if draft is not None and (draft.from_level != level or draft.owner_sub != character.owner_sub):
            session.delete(draft)  # la fiche a changé de niveau (ou de main) : ce brouillon est périmé
            session.flush()
            draft = None
        method = self._method(character, request_id)
        if level >= 20:
            raise VersionConflict('Maximum level', 'no_pending_level')
        if draft is None:
            draft = LevelUpDraft(character_id=character.id, owner_sub=character.owner_sub, from_level=level,
                                 class_ref=state['class_levels'][-1], hit_points_method=method,
                                 hit_points_roll=self._cancelled_roll(session, character) if method == 'roll' else None,
                                 operation_id=str(uuid4()))
            session.add(draft)
            session.commit()
            session.refresh(draft)
        return draft

    @staticmethod
    def _cancelled_roll(session, character):
        """Dé de vie d'une montée annulée par le MJ (XP-12) : la refaire ne le relance pas."""
        from sqlmodel import select
        from .history import Revision
        from .state_history import LevelUpCancellation
        cancel = session.exec(select(LevelUpCancellation).where(LevelUpCancellation.character_id == character.id)
                              .order_by(LevelUpCancellation.version.desc())).first()
        if cancel is None or session.exec(select(Revision).where(
                Revision.character_id == character.id, Revision.kind == 'level_up',
                Revision.version > cancel.version)).first() is not None:
            return None
        return cancel.hit_points_roll

    def _options(self, character, draft, request_id, lang):
        body = {'state': character.data['progression'], 'class_ref': draft.class_ref, 'selections': draft.selections}
        return self.rules.level_up_options(character.edition_id, character.adapter_version, lang, body, request_id)['data']

    def _hit_points(self, draft, options):
        gains = options['gains']['hit_points']
        if draft.hit_points_method == 'average':
            return {'method': 'average', 'roll': None, 'gain': gains['average'], 'die': gains['die']}
        gain = None
        if draft.hit_points_roll is not None:
            gain = max(gains['minimum_per_level'], draft.hit_points_roll + gains['constitution_modifier'])
        return {'method': 'roll', 'roll': draft.hit_points_roll, 'gain': gain, 'die': gains['die']}

    def _view(self, character, draft, options):
        steps = [step for step in ORDER if step in options['steps'] or step == 'review']
        return {'character_id': character.id, 'name': character.name, 'from_level': draft.from_level,
                'level': options['level'], 'class_ref': draft.class_ref, 'class_label': options.get('class_label'),
                'class_level': options['class_level'], 'subclass_ref': options.get('subclass_ref'),
                'step': draft.step, 'steps': steps, 'gains': options['gains'],
                'hit_points': self._hit_points(draft, options),
                'fields': [field for field in options['fields'] if field['step'] == draft.step],
                'selections': draft.selections, 'operation_id': draft.operation_id,
                'expected_version': character.version}

    # ---- parcours ----
    def get(self, principal, character_id, request_id, lang='en'):
        with Session(self.engine) as session:
            character = self._character(session, principal, character_id)
            draft = self._draft(session, character, request_id)
            return self._view(character, draft, self._options(character, draft, request_id, lang))

    def save(self, principal, character_id, step, values, request_id, lang='en'):
        """Enregistre une étape après vérification par le moteur, puis passe à la suivante."""
        if step not in ORDER[:-1] or not isinstance(values, dict):
            raise ValueError('Invalid level-up step')
        with Session(self.engine) as session:
            character = self._character(session, principal, character_id)
            draft = self._draft(session, character, request_id)
            options = self._options(character, draft, request_id, lang)
            if step not in options['steps']:
                raise ValueError('Step not offered at this level')
            if step == 'hit_points':
                if values:
                    raise ValueError('Hit points take no value')
                if draft.hit_points_method == 'roll' and draft.hit_points_roll is None:
                    draft.hit_points_roll = secrets.randbelow(options['gains']['hit_points']['die']) + 1
            else:
                before = {field['name'] for field in options['fields'] if field['step'] == step}
                # Revenir sur une étape efface les choix des étapes suivantes, qui peuvent en dépendre.
                later = set(ORDER[ORDER.index(step) + 1:])
                kept = {name: value for name, value in draft.selections.items()
                        if self._step_of(name) not in later and self._step_of(name) != step}
                # Les champs d'une étape dépendent de ses choix (un autre don a ses propres choix) : le moteur
                # les recalcule avec les nouvelles valeurs, celles d'un champ disparu sont abandonnées.
                after = {field['name'] for field in self.rules.level_up_options(
                    character.edition_id, character.adapter_version, lang,
                    {'state': character.data['progression'], 'class_ref': draft.class_ref,
                     'selections': kept | values}, request_id)['data']['fields'] if field['step'] == step}
                if not set(values) <= before | after:
                    raise LevelUpRefused([{'field': name, 'code': 'unknown_field', 'message': ''}
                                          for name in sorted(set(values) - before - after)])
                selections = kept | {name: value for name, value in values.items() if name in after}
                checked = self.rules.level_up_check(character.edition_id, character.adapter_version, lang, {
                    'state': character.data['progression'], 'class_ref': draft.class_ref,
                    'selections': selections}, request_id)['data']
                if not checked['valid']:
                    raise LevelUpRefused(checked['errors'])
                draft.selections = selections
                if after != before:
                    # Nouveaux choix à faire sur cette étape : le joueur y reste.
                    return self._commit(session, character, draft, request_id, lang)
            following = [name for name in ORDER if name in options['steps'] or name == 'review']
            draft.step = following[following.index(step) + 1]
            return self._commit(session, character, draft, request_id, lang)

    def _commit(self, session, character, draft, request_id, lang):
        draft.updated_at = datetime.now(timezone.utc)
        session.add(draft)
        session.commit()
        session.refresh(draft)
        return self._view(character, draft, self._options(character, draft, request_id, lang))

    def suggest(self, principal, character_id, question, request_id, labels, lang='en'):
        """XP-11 : suggestion de l'IA pour l'étape en cours, au joueur propriétaire seulement. L'IA reçoit les choix
        valides publiés par le moteur ; on ne garde que les choix encore dans ces listes et acceptés par le moteur."""
        from .level_up_suggestion import allowed
        with Session(self.engine) as session:
            character = self._character(session, principal, character_id)
            draft = self._draft(session, character, request_id)
            options = self._options(character, draft, request_id, lang)
        fields = {field['name']: field for field in options['fields'] if field['step'] == draft.step}
        if draft.step in ('hit_points', 'review') or not fields:
            raise VersionConflict('No choice to suggest', 'no_choice_to_suggest')
        label = lambda ref: str(labels.get(ref) or ref)[:200]
        payload = {'owner_sub': character.owner_sub, 'character_id': character.id, 'lang': lang,
                   'question': question, 'step': draft.step,
                   'character': {'name': character.name, 'class_label': label(draft.class_ref),
                                 'level': options['level'], 'class_level': options['class_level']},
                   'fields': [{'name': name, 'kind': field['kind'], 'count': field['count'],
                               'minimum': field['minimum'], 'maximum': field['maximum'],
                               'options': [{'ref': option, 'label': label(option)} for option in field['options']]}
                              for name, field in fields.items()]}
        answer = self.suggestions.suggest(payload, request_id)
        offered = len(answer['picks'])
        picks = {}
        for pick in answer['picks']:
            name = pick.get('field')
            if name in fields and name not in picks and allowed(fields[name], pick.get('value')):
                picks[name] = pick['value']
        kept = {name: value for name, value in draft.selections.items()
                if self._step_of(name) != draft.step and self._step_of(name) in ORDER[:ORDER.index(draft.step)]}
        for _ in range(2):
            if not picks:
                break
            checked = self.rules.level_up_check(character.edition_id, character.adapter_version, lang, {
                'state': character.data['progression'], 'class_ref': draft.class_ref,
                'selections': kept | picks}, request_id)['data']
            if checked['valid']:
                break
            # Le moteur refuse : les champs en cause sont retirés, puis tout est revérifié une fois.
            refused = {error.get('field') for error in checked['errors']}
            picks = {name: value for name, value in picks.items() if name not in refused} if refused & set(picks) else {}
        else:
            picks = {}
        # Sans choix gardé, ou avec un choix écarté, le texte de l'IA pourrait conseiller un choix interdit : il est remplacé.
        explanation = answer['explanation'] if picks and len(picks) == offered else FILTERED[lang if lang in FILTERED else 'en']
        return {'step': draft.step, 'explanation': explanation,
                'picks': [{'field': name, 'value': value,
                           'labels': [label(v) for v in (value if isinstance(value, list) else [value])]}
                          for name, value in picks.items()]}

    def guard_direct(self, principal, character_id, request_id):
        """La montée directe d'une fiche de campagne ne contourne ni le dé de vie ni le réglage de la campagne."""
        with Session(self.engine) as session:
            character = self.repository._owned(session, character_id, principal, 'characters:write')
            if character.campaign_ref is None:
                return
            draft = session.get(LevelUpDraft, character.id)
            rolled = draft is not None and draft.hit_points_roll is not None
            if rolled or self.experience._settings(character.campaign_ref, request_id)['hit_points'] == 'roll':
                raise VersionConflict('Rolled hit points come from the level-up assistant', 'use_level_up_assistant')

    def back(self, principal, character_id, step, request_id, lang='en'):
        """Revenir à une étape déjà franchie (le dé lancé reste acquis)."""
        with Session(self.engine) as session:
            character = self._character(session, principal, character_id)
            draft = self._draft(session, character, request_id)
            options = self._options(character, draft, request_id, lang)
            steps = [name for name in ORDER if name in options['steps'] or name == 'review']
            if step not in steps or steps.index(step) > steps.index(draft.step):
                raise ValueError('Step not reached yet')
            draft.step = step
            session.add(draft)
            session.commit()
            session.refresh(draft)
            return self._view(character, draft, options)

    @staticmethod
    def _step_of(name):
        head = name.split('.')[0]
        return ('subclass' if head == 'subclass_ref' else 'feat' if head == 'feat' else
                'spells' if head in ('spells', 'savant_spells', 'style_cantrips', 'arcanum') else 'features')

    def apply(self, principal, character_id, operation_id, request_id, catalog, lang='en'):
        """Vérification complète par le moteur, puis montée de niveau atomique de la fiche."""
        with Session(self.engine) as session:
            character = self._character(session, principal, character_id)
            # Déjà appliquée (même si le brouillon n'a pas pu être effacé) : même résultat.
            replay = self._replayed(session, character, operation_id)
            if replay is not None:
                return replay
            draft = session.get(LevelUpDraft, character.id)
            if draft is None or draft.operation_id != operation_id:
                raise VersionConflict('No level-up in progress', 'level_up_draft_missing')
            draft = self._draft(session, character, request_id)
            if draft.step != 'review':
                raise VersionConflict('Level-up not finished', 'level_up_unfinished')
            hit_points = ({'method': 'average'} if draft.hit_points_method == 'average'
                          else {'method': 'roll', 'roll': draft.hit_points_roll})
            if hit_points.get('roll', 0) is None:
                raise VersionConflict('Hit Die not rolled', 'level_up_unfinished')
            checked = self.rules.level_up_check(character.edition_id, character.adapter_version, lang, {
                'state': character.data['progression'], 'class_ref': draft.class_ref,
                'selections': draft.selections, 'complete': True, 'hit_points': hit_points}, request_id)['data']
            if not checked['valid']:
                raise LevelUpRefused(checked['errors'])
            expected = character.version
        result = self.repository.level_up(principal, character_id, {
            'expected_version': expected, 'operation_id': operation_id, 'change': checked['change']}, catalog)
        with Session(self.engine) as session:
            draft = session.get(LevelUpDraft, character_id)
            if draft is not None and draft.operation_id == operation_id:
                session.delete(draft)
                session.commit()
        return result

    def _replayed(self, session, character, operation_id):
        from sqlmodel import select
        from .history import Revision
        row = session.exec(select(Revision).where(Revision.character_id == character.id,
                                                  Revision.operation_id == operation_id,
                                                  Revision.kind == 'level_up')).first()
        if row is None:
            return None
        if session.exec(select(Revision).where(Revision.character_id == character.id,
                                               Revision.kind == 'level_up_cancel',
                                               Revision.version > row.version)).first() is not None:
            raise VersionConflict('Level-up cancelled by the GM', 'level_up_cancelled')
        return dict(row.snapshot) | {'id': character.id, 'version': row.version}
