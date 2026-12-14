"""Portrait association delegates ownership verification and receipts to REST."""
from rpg_characters.core.sso import login_redirect
from urllib.parse import urlencode
from uuid import UUID

from fastapi import Request
from fastapi.responses import RedirectResponse

from .frontend_join import safe_return, with_character


PORTRAIT_TEXT = {
    'en': {'portrait': 'Portrait', 'portrait_associate': 'Associate a portrait',
           'portrait_asset': 'Media asset reference',
           'portrait_note': 'Paste the reference of an existing portrait you own in Media.',
           'portrait_current': 'Associated portrait', 'portrait_generate': 'Generate a portrait',
           'portrait_prompt': 'Describe the portrait', 'portrait_job': 'Portrait generation',
           'portrait_pending': 'Generation is in progress. Refresh this page later.',
           'portrait_failed': 'Generation could not complete. You can try again.',
           'portrait_step': 'Your portrait', 'portrait_mine': 'Generate my portrait',
           'portrait_skip': 'Continue without a portrait', 'portrait_use': 'Use this portrait and continue',
           'portrait_step_note': 'Your character is created. Add a portrait now, or later from the sheet.',
           'portrait_disabled': 'Portrait generation is not available right now.'},
    'fr': {'portrait': 'Portrait', 'portrait_associate': 'Associer un portrait',
           'portrait_asset': 'Référence du portrait Media',
           'portrait_note': 'Collez la référence d’un portrait existant dont vous êtes propriétaire dans Media.',
           'portrait_current': 'Portrait associé', 'portrait_generate': 'Générer un portrait',
           'portrait_prompt': 'Décrivez le portrait', 'portrait_job': 'Génération du portrait',
           'portrait_pending': 'La génération est en cours. Actualisez cette page plus tard.',
           'portrait_failed': 'La génération a échoué. Vous pouvez réessayer.',
           'portrait_step': 'Ton portrait', 'portrait_mine': 'Générer mon portrait',
           'portrait_skip': 'Continuer sans portrait', 'portrait_use': 'Utiliser ce portrait et continuer',
           'portrait_step_note': 'Ton personnage est créé. Ajoute un portrait maintenant, ou plus tard depuis la fiche.',
           'portrait_disabled': 'La génération de portrait n’est pas disponible pour le moment.'},
}


def register_portrait(app, *, principal, actor_or_login, form_data, one, rest, failure, render, language, headers,
                      hub_origin):
    def back_to(form_or_query):
        """R-3 return target (a hub seat), re-validated at every step; an invalid one is silently dropped."""
        value = form_or_query.get('return_to')
        if isinstance(value, list):
            value = value[0] if len(value) == 1 else None
        return safe_return(value)

    def step_query(request, return_to):
        return urlencode({'lang': language(request), **({'return_to': return_to} if return_to else {})})

    async def owned(request, ident, actor):
        status, character = await rest(request, 'GET', '/api/v1/characters/' + str(ident))
        if status == 200 and character.get('owner_sub') != actor['sub']: status = 403
        return status, character

    @app.get('/characters/{ident}/portrait-step', include_in_schema=False)
    async def portrait_step(request: Request, ident: UUID):
        actor = actor_or_login(request)
        if actor is None:
            return login_redirect(request)
        return_to = back_to(request.query_params)
        if return_to is None:
            return RedirectResponse('/characters/' + str(ident) + '?lang=' + language(request), 303, headers=headers)
        status, character = await owned(request, ident, actor)
        if status != 200:
            return failure(request, status, actor)
        # R-5: the hub sends a pregen's portrait prompt to prefill the form; anything unusable is ignored.
        prompt = request.query_params.get('prompt', '').strip()
        return render(request, 'portrait_job.html', actor=actor, character=character, ident=str(ident),
                      job=None, step=True, return_to=return_to, asset_ref=None,
                      prompt=prompt if 1 <= len(prompt) <= 600 else None,
                      profile_owner='characters:write' in actor['scope'])

    @app.get('/characters/{ident}/portrait-step/continue', include_in_schema=False)
    async def portrait_continue(request: Request, ident: UUID):
        actor = actor_or_login(request)
        if actor is None:
            return login_redirect(request)
        return_to = back_to(request.query_params)
        if return_to is None:
            return RedirectResponse('/characters/' + str(ident) + '?lang=' + language(request), 303, headers=headers)
        status, character = await owned(request, ident, actor)
        if status != 200:
            return failure(request, status, actor)
        return RedirectResponse(with_character(hub_origin(), return_to, character['id']), 303, headers=headers)

    @app.post('/characters/{ident}/portrait', include_in_schema=False)
    async def portrait(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'operation_id', 'expected_version', 'asset_ref', 'return_to'}:
            return failure(request, 422, actor)
        try:
            body = {'operation_id': one(form, 'operation_id'),
                    'expected_version': int(one(form, 'expected_version')),
                    'asset_ref': one(form, 'asset_ref').strip()}
        except ValueError:
            return failure(request, 422, actor)
        status, character = await rest(request, 'PATCH', '/api/v1/characters/' + str(ident) + '/portrait',
                                       body=body, form=form)
        if status != 200:
            return failure(request, status, actor)
        return_to = back_to(form)
        if return_to:
            return RedirectResponse(with_character(hub_origin(), return_to, character['id']), 303, headers=headers)
        return RedirectResponse('/characters/' + str(ident) + '?lang=' + language(request),
                                303, headers=headers)

    @app.post('/characters/{ident}/portrait-jobs', include_in_schema=False)
    async def create_job(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'prompt', 'return_to'}:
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
                                + '?' + step_query(request, back_to(form)), 303, headers=headers)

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
        return_to = back_to(request.query_params)
        return render(request, 'portrait_job.html', actor=actor, character=character,
                      ident=str(ident), job=result, asset_ref=ref, step=False, return_to=return_to,
                      form_hub=bool(return_to), profile_owner=character.get('owner_sub') == actor['sub'] and 'characters:write' in actor['scope'])
