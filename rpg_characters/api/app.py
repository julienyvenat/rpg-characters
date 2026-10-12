from contextlib import asynccontextmanager
from time import perf_counter
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException

from rpg_characters.config import Settings
from rpg_characters.core.auth import IdentityVerifier, read_principal
from rpg_characters.core.observability import LOGGER, configure_logging
from rpg_characters.core.rules import RulesClient, RulesError


def create_app(settings=None, *, rules_transport=None, identity_transport=None, sso_settings=None, sso_transport=None):
    settings = settings or Settings.from_env()
    configure_logging()
    identity = IdentityVerifier(settings, transport=identity_transport)
    rules = RulesClient(settings, rules_transport)

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            rules.close()

    app = FastAPI(title='rpg-characters', version='0.1.0', docs_url='/api/docs',
                  redoc_url=None, openapi_url='/api/openapi.json', lifespan=lifespan)
    app.state.identity = identity
    app.state.rules = rules

    def error(request, status, headers=None):
        codes = {401: 'unauthorized', 403: 'forbidden', 404: 'not_found',
                 422: 'validation_error', 500: 'internal_error', 503: 'service_unavailable'}
        lang = request.query_params.get('lang', 'en')
        message = 'Échec de la requête' if lang == 'fr' else 'Request failed'
        return JSONResponse({'error': {'code': codes.get(status, 'bad_request'), 'message': message, 'details': []},
                             'request_id': request.state.request_id}, status_code=status, headers=headers)

    @app.middleware('http')
    async def correlated(request, call_next):
        try:
            request_id = str(UUID(request.headers.get('X-Request-ID', '')))
        except ValueError:
            request_id = str(uuid4())
        request.state.request_id = request_id
        start = perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            response = error(request, 500)
        response.headers['X-Request-ID'] = request_id
        response.headers['Cache-Control'] = 'no-store'
        LOGGER.info('HTTP request completed', extra={'event': 'http_request', 'request_id': request_id,
                    'method': request.method, 'route': getattr(request.scope.get('route'), 'path', 'unmatched'),
                    'status': response.status_code, 'duration_ms': round((perf_counter() - start)*1000, 3)})
        return response

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        return error(request, exc.status_code, exc.headers)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    async def invalid(request, exc):
        return error(request, 422)

    @app.exception_handler(RulesError)
    async def dependency(request, exc):
        return error(request, 404 if exc.code == 'not_found' else 503)

    @app.get('/healthz', include_in_schema=False)
    def healthz():
        return {'status': 'ok', 'service': 'rpg-characters'}

    @app.get('/api/v1/reference/editions/{edition}/entity-types', description='Diagnostic du client rules ; aucune mécanique de personnage calculée.')
    def types(request: Request, edition: str, lang: Literal['en', 'fr'] = 'en',
              principal: dict = Depends(read_principal)):
        return rules.get(edition, lang, request_id=request.state.request_id)

    @app.get('/api/v1/reference/editions/{edition}/entities/{typ}/{slug}')
    def entity(request: Request, edition: str, typ: str, slug: str, lang: Literal['en', 'fr'] = 'en',
               principal: dict = Depends(read_principal)):
        return rules.get(edition, lang, typ=typ, slug=slug, request_id=request.state.request_id)
    from rpg_characters.core.sso import SSOSettings, register_sso
    register_sso(app, sso_settings or SSOSettings.from_env('characters', settings), identity, transport=sso_transport)
    return app
