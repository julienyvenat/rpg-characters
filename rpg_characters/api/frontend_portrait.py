"""Portrait association delegates ownership verification and receipts to REST."""
from uuid import UUID

from fastapi import Request
from fastapi.responses import RedirectResponse


PORTRAIT_TEXT = {
    'en': {'portrait': 'Portrait', 'portrait_associate': 'Associate a portrait',
           'portrait_asset': 'Media asset reference',
           'portrait_note': 'Paste the reference of an existing portrait you own in Media.',
           'portrait_current': 'Associated portrait'},
    'fr': {'portrait': 'Portrait', 'portrait_associate': 'Associer un portrait',
           'portrait_asset': 'Référence du portrait Media',
           'portrait_note': 'Collez la référence d’un portrait existant dont vous êtes propriétaire dans Media.',
           'portrait_current': 'Portrait associé'},
}


def register_portrait(app, *, principal, form_data, one, rest, failure, language, headers):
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
