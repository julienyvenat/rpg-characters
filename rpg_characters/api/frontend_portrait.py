"""Portrait association delegates ownership verification and receipts to REST."""
from rpg_characters.core.sso import login_redirect
from uuid import UUID

from fastapi import Request
from fastapi.responses import RedirectResponse


PORTRAIT_TEXT = {
    'en': {'portrait': 'Portrait', 'portrait_associate': 'Associate a portrait',
           'portrait_asset': 'Media asset reference',
           'portrait_note': 'Paste the reference of an existing portrait you own in Media.',
           'portrait_current': 'Associated portrait', 'portrait_generate': 'Generate a portrait',
           'portrait_prompt': 'Describe the portrait', 'portrait_job': 'Portrait generation',
           'portrait_pending': 'Generation is in progress. Refresh this page later.',
           'portrait_failed': 'Generation could not complete. You can try again.'},
    'fr': {'portrait': 'Portrait', 'portrait_associate': 'Associer un portrait',
           'portrait_asset': 'Référence du portrait Media',
           'portrait_note': 'Collez la référence d’un portrait existant dont vous êtes propriétaire dans Media.',
           'portrait_current': 'Portrait associé', 'portrait_generate': 'Générer un portrait',
           'portrait_prompt': 'Décrivez le portrait', 'portrait_job': 'Génération du portrait',
           'portrait_pending': 'La génération est en cours. Actualisez cette page plus tard.',
           'portrait_failed': 'La génération a échoué. Vous pouvez réessayer.'},
}


def register_portrait(app, *, principal, actor_or_login, form_data, one, rest, failure, render, language, headers):
    @app.post('/characters/{ident}/portrait', include_in_schema=False)
    async def portrait(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'operation_id', 'expected_version', 'asset_ref'}:
            return failure(request, 422, actor)
        try:
            body = {'operation_id': one(form, 'operation_id'),
                    'expected_version': int(one(form, 'expected_version')),
                    'asset_ref': one(form, 'asset_ref').strip()}
        except ValueError:
            return failure(request, 422, actor)
        status, _ = await rest(request, 'PATCH', '/api/v1/characters/' + str(ident) + '/portrait',
                               body=body, form=form)
        if status != 200:
            return failure(request, status, actor)
        return RedirectResponse('/characters/' + str(ident) + '?lang=' + language(request),
                                303, headers=headers)

    @app.post('/characters/{ident}/portrait-jobs', include_in_schema=False)
    async def create_job(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'prompt'}:
            return failure(request, 422, actor)
        try:
            prompt = one(form, 'prompt').strip()
            if not 1 <= len(prompt) <= 600: raise ValueError()
        except ValueError:
            return failure(request, 422, actor)
        status, result = await rest(request, 'POST',
            '/api/v1/characters/' + str(ident) + '/portrait-jobs',
            body={'prompt': prompt}, form=form)
        if status != 202:
            return failure(request, status, actor)
        try:
            job_id = UUID(result['id'].removeprefix('job/'))
            if result['id'] != 'job/' + str(job_id): raise ValueError()
        except (KeyError, TypeError, ValueError):
            return failure(request, 503, actor)
        return RedirectResponse('/characters/' + str(ident) + '/portrait-jobs/' + str(job_id)
                                + '?lang=' + language(request), 303, headers=headers)

    @app.get('/characters/{ident}/portrait-jobs/{job_id}', include_in_schema=False)
    async def job_status(request: Request, ident: UUID, job_id: UUID):
        actor = actor_or_login(request)
        if actor is None:
            return login_redirect(request)
        status, result = await rest(request, 'GET',
            '/api/v1/characters/' + str(ident) + '/portrait-jobs/' + str(job_id))
        if status != 200:
            return failure(request, status, actor)
        status, character = await rest(request, 'GET', '/api/v1/characters/' + str(ident))
        if status != 200:
            return failure(request, status, actor)
        assets = result.get('asset_ids', []) if result.get('status') == 'done' else []
        ref = 'media:' + assets[0] if len(assets) == 1 and isinstance(assets[0], str) else None
        return render(request, 'portrait_job.html', actor=actor, character=character,
                      ident=str(ident), job=result, asset_ref=ref,
                      profile_owner=character.get('owner_sub') == actor['sub'] and 'characters:write' in actor['scope'])
