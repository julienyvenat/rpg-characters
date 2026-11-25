"""Owner-only media job and private portrait reads for character sheets."""
from uuid import UUID
from typing import Literal

from fastapi import Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import Field

from rpg_characters.core.auth import read_principal
from rpg_characters.core.character import StrictModel
from rpg_characters.core.media_jobs import CharacterPortraitMedia


class PortraitPrompt(StrictModel):
    prompt: str = Field(min_length=1, max_length=600)


def register_portrait_jobs(app, settings, repository, *, mutation, media_transport=None, tokens=None):
    media = CharacterPortraitMedia(settings, transport=media_transport, tokens=tokens)

    @app.post('/api/v1/characters/{ident}/portrait-jobs', status_code=202)
    def create_job(request: Request, ident: UUID, value: PortraitPrompt,
                   lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        character_id = 'character/' + str(ident)
        owner, campaign, _ = repository.portrait_owner_context(principal, character_id, write=True)
        result = media.create(owner, campaign, value.prompt, lang,
                              request.state.request_id)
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
