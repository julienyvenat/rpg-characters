"""Owner-only media job and private portrait reads for character sheets."""
from uuid import UUID, uuid5
from typing import Literal

from fastapi import Depends, HTTPException, Path, Request
from fastapi.responses import Response
from pydantic import Field

from rpg_characters.core.access import DependencyUnavailable
from rpg_characters.core.auth import read_principal
from rpg_characters.core.character import StrictModel
from rpg_characters.core.history import VersionConflict
from rpg_characters.core.media_jobs import CharacterPortraitMedia
from rpg_characters.core.table_flow import ProposePortrait


CAMPAIGN_SLUG = r'^[a-z0-9]+(?:[_-][a-z0-9]+)*$'


class PortraitPrompt(StrictModel):
    prompt: str = Field(min_length=1, max_length=600)


def register_portrait_jobs(app, settings, repository, *, mutation, media_transport=None, tokens=None):
    media = CharacterPortraitMedia(settings, transport=media_transport, tokens=tokens)

    @app.post('/api/v1/characters/{ident}/portrait-jobs', status_code=202)
    def create_job(request: Request, ident: UUID, value: PortraitPrompt,
                   lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        character_id = 'character/' + str(ident)
        owner, campaign, universe = repository.portrait_owner_context(principal, character_id, write=True,
                                                                      universe=True)
        result = media.create(owner, campaign, value.prompt, lang,
                              request.state.request_id, universe=universe)
        if repository.portrait_owner_context(principal, character_id, write=True)[:2] != (owner, campaign):
            raise HTTPException(409)
        return result

    @app.get('/api/v1/characters/{ident}/portrait-jobs/{job_id}')
    def job_status(request: Request, ident: UUID, job_id: UUID,
                   principal=Depends(read_principal)):
        character_id = 'character/' + str(ident)
        owner, campaign, _ = repository.portrait_owner_context(principal, character_id)
        result = media.status(owner, campaign, str(job_id), request.state.request_id)
        if repository.portrait_owner_context(principal, character_id)[:2] != (owner, campaign):
            raise HTTPException(409)
        return result

    @app.get('/api/v1/characters/{ident}/portrait-image')
    def portrait_image(request: Request, ident: UUID, principal=Depends(read_principal)):
        character_id = 'character/' + str(ident)
        owner, campaign, asset_ref = repository.portrait_owner_context(principal, character_id)
        if asset_ref is None:
            raise HTTPException(404)
        content, media_type = media.file(owner, campaign, asset_ref, request.state.request_id)
        if repository.portrait_owner_context(principal, character_id) != (owner, campaign, asset_ref):
            raise HTTPException(409)
        return Response(content, media_type=media_type,
                        headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    def propose_portrait(request, character_id, value, principal):
        target = repository.portrait_proposal_target(principal, character_id)
        job = media.restyle(target[0], target[1], target[2], target[3], request.state.request_id)
        if job['status'] == 'failed':
            raise DependencyUnavailable()
        return repository.propose_portrait(principal, character_id, value, target, job)

    @app.post('/api/v1/characters/{ident}/portrait-proposals', status_code=201)
    def create_portrait_proposal(request: Request, ident: UUID, value: ProposePortrait, principal=Depends(mutation)):
        """Direction artistique par univers, lot 5 : le MJ propose au joueur son portrait au style de l'univers."""
        return propose_portrait(request, 'character/' + str(ident), value, principal)

    @app.post('/api/v1/campaigns/{campaign}/portrait-proposals')
    def create_campaign_portrait_proposals(request: Request, value: ProposePortrait,
                                           campaign: str = Path(pattern=CAMPAIGN_SLUG, max_length=100),
                                           principal=Depends(mutation)):
        """Pour tous les personnages de joueurs de la campagne qui ont un portrait ; un refus n'arrête pas les autres."""
        proposed, skipped = [], []
        for character_id in repository.portrait_proposal_candidates(principal, 'campaign/' + campaign,
                                                                     request.state.request_id):
            operation = str(uuid5(UUID(value.operation_id), character_id))
            try:
                proposed.append(propose_portrait(request, character_id, ProposePortrait(operation_id=operation),
                                                 principal)['id'])
            except (LookupError, PermissionError, ValueError, VersionConflict, DependencyUnavailable):
                skipped.append(character_id)
        return {'proposed': proposed, 'skipped': skipped}

    @app.get('/api/v1/characters/{ident}/portrait-proposal')
    def portrait_proposal(request: Request, ident: UUID, principal=Depends(read_principal)):
        """Le propriétaire seul : la proposition en attente, montrée une fois le nouveau portrait prêt."""
        character_id = 'character/' + str(ident)
        owner, campaign, proposal = repository.portrait_proposal(principal, character_id)
        if proposal is not None and not proposal['change'].get('asset'):
            try:
                job = media.status(owner, campaign, proposal['change']['job_ref'].removeprefix('job/'),
                                   request.state.request_id)
            except DependencyUnavailable:
                job = None  # media indisponible : la carte attendra le prochain affichage
            if job is not None:
                repository.portrait_proposal_ready(proposal['id'], job)
                owner, campaign, proposal = repository.portrait_proposal(principal, character_id)
        ready = proposal is not None and bool(proposal['change'].get('asset'))
        return {'proposal': proposal if ready else None}

    @app.get('/api/v1/characters/{ident}/portrait-proposal/image')
    def portrait_proposal_image(request: Request, ident: UUID, principal=Depends(read_principal)):
        character_id = 'character/' + str(ident)
        owner, campaign, proposal = repository.portrait_proposal(principal, character_id)
        asset_ref = proposal['change'].get('asset') if proposal else None
        if asset_ref is None:
            raise HTTPException(404)
        content, media_type = media.file(owner, campaign, asset_ref, request.state.request_id)
        if repository.portrait_proposal(principal, character_id) != (owner, campaign, proposal):
            raise HTTPException(409)
        return Response(content, media_type=media_type,
                        headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})

    @app.get('/api/v1/characters/{ident}/revealed-portrait-image')
    def revealed_portrait_image(request: Request, ident: UUID, principal=Depends(read_principal)):
        character_id = 'character/' + str(ident)
        context = repository.portrait_revealed_context(principal, character_id, request.state.request_id)
        result = media.revealed_file(*context, request.state.request_id)
        if result is None:
            raise HTTPException(404)
        if repository.portrait_revealed_context(principal, character_id, request.state.request_id) != context:
            raise HTTPException(409)
        content, media_type = result
        return Response(content, media_type=media_type,
                        headers={'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'})
