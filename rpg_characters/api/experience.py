"""REST de la progression (CDC XP et montée de niveau, lots 0 et 1) : XP, jalons, journal des attributions."""
from typing import Literal
from uuid import UUID

from fastapi import Depends, Path, Request
from sqlmodel import Session

from rpg_characters.core.auth import read_principal
from rpg_characters.core.character import Character
from rpg_characters.core.experience import AwardMilestone, AwardXp, Cancel, Decide, Experience, ExperienceRules

CAMPAIGN = Path(pattern=r'^[a-z0-9]+(?:-[a-z0-9]+)*$', max_length=64)


def register_experience(app, settings, repository, access, rules=None, *, mutation):
    experience = Experience(repository.engine, access, rules or ExperienceRules(settings))
    app.state.experience = experience

    def ref(campaign):
        return 'campaign/' + campaign

    @app.get('/api/v1/campaigns/{campaign}/progression',
             description='Progression du groupe (XP-5, XP-7, XP-8) : mode de la campagne, XP et montée en attente de chaque '
                         'personnage, journal des attributions (les propositions du MJ IA restent réservées au MJ).')
    def progression(request: Request, campaign: str = CAMPAIGN, lang: Literal['en', 'fr'] = 'en',
                    principal=Depends(read_principal)):
        return experience.overview(principal, ref(campaign), request.state.request_id, lang)

    @app.post('/api/v1/campaigns/{campaign}/xp-awards', status_code=201,
              description="XP d'une rencontre (calculée par rpg-rules) ou ajoutée à la main, partagée entre les personnages "
                          'de la campagne, absents compris sauf réglage contraire (XP-2, XP-5, XP-6). MJ humain ou MJ IA.')
    def award_xp(request: Request, body: AwardXp, campaign: str = CAMPAIGN, principal=Depends(mutation)):
        return experience.award_xp(principal, ref(campaign), body, request.state.request_id)

    @app.post('/api/v1/campaigns/{campaign}/milestones', status_code=201,
              description='Jalon atteint (XP-3, XP-4) : validé par le MJ humain, proposé par le MJ IA (validé directement '
                          'si la campagne n’a pas de MJ humain). Un jalon validé met une montée de niveau en attente pour tous.')
    def award_milestone(request: Request, body: AwardMilestone, campaign: str = CAMPAIGN, principal=Depends(mutation)):
        return experience.award_milestone(principal, ref(campaign), body, request.state.request_id)

    @app.post('/api/v1/campaigns/{campaign}/awards/{award}/decision',
              description='Le MJ humain valide ou rejette un jalon proposé par le MJ IA.')
    def decide(request: Request, award: UUID, body: Decide, campaign: str = CAMPAIGN, principal=Depends(mutation)):
        return experience.decide(principal, ref(campaign), 'award/' + str(award), body, request.state.request_id)

    @app.post('/api/v1/campaigns/{campaign}/awards/{award}/cancel',
              description='Le MJ humain annule une attribution ; elle reste au journal, marquée annulée.')
    def cancel(request: Request, award: UUID, body: Cancel, campaign: str = CAMPAIGN, principal=Depends(mutation)):
        return experience.cancel(principal, ref(campaign), 'award/' + str(award), body, request.state.request_id)

    @app.get('/api/v1/characters/{ident}/progression',
             description='XP du personnage, seuil du niveau suivant et montée de niveau en attente (« Tu peux monter de niveau »).')
    def character_progression(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en',
                              principal=Depends(read_principal)):
        with Session(repository.engine) as session:
            character = session.get(Character, 'character/' + str(ident))
        if character is None or repository.permission(character, principal, request.state.request_id) is None:
            raise LookupError('Not found')
        return experience.character(character, request.state.request_id, lang)
