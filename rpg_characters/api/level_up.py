"""REST de l'assistant de montée de niveau (CDC XP et montée de niveau, lot 2 : XP-8 à XP-10)."""
from typing import Any, Literal
from uuid import UUID

from fastapi import Depends, Request
from pydantic import Field

from rpg_characters.core.auth import read_principal
from rpg_characters.core.character import StrictModel
from rpg_characters.core.level_up_assistant import LevelUpAssistant
from rpg_characters.core.state_history import CancelLevelUp


class StepBody(StrictModel):
    step: Literal['hit_points', 'subclass', 'features', 'feat', 'spells']
    values: dict[str, Any] = Field(default_factory=dict, max_length=60)


class BackBody(StrictModel):
    step: Literal['hit_points', 'subclass', 'features', 'feat', 'spells', 'review']


class SuggestionBody(StrictModel):
    question: str = Field(default='', max_length=500)


class ApplyBody(StrictModel):
    operation_id: str = Field(min_length=36, max_length=36)


def register_level_up(app, repository, *, mutation, snapshot, suggestions=None):
    assistant = LevelUpAssistant(repository, app.state.experience, app.state.experience.rules, suggestions)
    app.state.level_up = assistant

    def ident_of(ident):
        return 'character/' + str(ident)

    @app.get('/api/v1/characters/{ident}/level-up/assistant',
             description="Assistant de montée de niveau : étape en cours, ce qu'apporte le niveau, choix de l'étape "
                         "(publiés par rpg-rules) et choix déjà faits. Démarre ou reprend la montée du joueur propriétaire.")
    def assistant_view(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        return assistant.get(principal, ident_of(ident), request.state.request_id, lang)

    @app.post('/api/v1/characters/{ident}/level-up/assistant/step',
              description="Enregistre une étape après vérification par rpg-rules (422 level_up_refused et erreurs par "
                          "champ sinon). L'étape hit_points lance le dé de vie une seule fois si la campagne le demande.")
    def assistant_step(request: Request, ident: UUID, body: StepBody, lang: Literal['en', 'fr'] = 'en',
                       principal=Depends(mutation)):
        return assistant.save(principal, ident_of(ident), body.step, body.values, request.state.request_id, lang)

    @app.post('/api/v1/characters/{ident}/level-up/assistant/back',
              description='Revient à une étape déjà franchie ; ses choix et ceux des étapes suivantes restent proposés.')
    def assistant_back(request: Request, ident: UUID, body: BackBody, lang: Literal['en', 'fr'] = 'en',
                       principal=Depends(mutation)):
        return assistant.back(principal, ident_of(ident), body.step, request.state.request_id, lang)

    @app.post('/api/v1/characters/{ident}/level-up/assistant/apply',
              description='Vérification complète par rpg-rules puis montée de niveau atomique de la fiche ; '
                          'rejouer le même operation_id rend le même résultat.')
    def assistant_apply(request: Request, ident: UUID, body: ApplyBody, lang: Literal['en', 'fr'] = 'en',
                        principal=Depends(mutation)):
        with_version = repository.authorize_mutation(principal, request.state.request_id,
                                                     character_id=ident_of(ident))
        return assistant.apply(principal, ident_of(ident), body.operation_id, request.state.request_id,
                               snapshot(request, lang, with_version), lang)

    @app.post('/api/v1/characters/{ident}/level-up/assistant/suggestion',
              description="Suggestion de l'IA (rpg-gm-agents) pour l'étape en cours, au joueur propriétaire : seulement des "
                          "choix valides publiés par rpg-rules et revérifiés par lui ; rien n'est enregistré. 409 "
                          "no_choice_to_suggest sur les étapes sans choix (points de vie, récapitulatif).")
    def assistant_suggestion(request: Request, ident: UUID, body: SuggestionBody, lang: Literal['en', 'fr'] = 'en',
                             principal=Depends(mutation)):
        version = repository.authorize_mutation(principal, request.state.request_id, character_id=ident_of(ident))
        labels = snapshot(request, lang, version)['data']['labels']
        return assistant.suggest(principal, ident_of(ident), body.question, request.state.request_id, labels, lang)

    @app.post('/api/v1/characters/{ident}/level-up/cancel',
              description="MJ humain de la campagne (characters:state) : annule la dernière montée de niveau de la fiche, "
                          "qui revient à son niveau précédent ; la montée redevient en attente et le joueur la refait avec "
                          "l'assistant (même dé de vie). 409 level_up_not_cancellable s'il n'y a pas de montée à annuler.")
    def cancel_level_up(request: Request, ident: UUID, body: CancelLevelUp, lang: Literal['en', 'fr'] = 'en',
                        principal=Depends(mutation)):
        version = repository.authorize_mutation(principal, request.state.request_id, character_id=ident_of(ident),
                                                scope='characters:state')
        return repository.cancel_level_up(principal, ident_of(ident), body.model_dump(),
                                          snapshot(request, lang, version), request.state.request_id)
