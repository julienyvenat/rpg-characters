from contextlib import asynccontextmanager
from datetime import datetime, timezone
import hmac
import json
import os
import threading
from time import monotonic, perf_counter
from typing import Literal
from uuid import UUID, uuid4

from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, Response
from sqlalchemy import text
from starlette.exceptions import HTTPException

from rpg_characters.config import Settings
from rpg_characters.core.auth import IdentityVerifier, read_principal
from rpg_characters.core.observability import CONTEXT, JOURNAL, LOGGER, begin, configure_logging
from rpg_characters.core.rules import RulesClient, RulesError
from rpg_characters.core.level_up_assistant import LevelUpRefused

# Démarrage du processus (dernier redémarrage), au format des horodatages de logs.
STARTED_AT = datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def create_app(settings=None, *, rules_transport=None, identity_transport=None, sso_settings=None, sso_transport=None, access_gateway=None, media_transport=None, hub_transport=None, experience_rules=None, inventory_rules=None):
    settings = settings or Settings.from_env()
    configure_logging()
    identity = IdentityVerifier(settings, transport=identity_transport)
    rules = RulesClient(settings, rules_transport)

    @asynccontextmanager
    async def lifespan(app):
        try:
            async with app.state.mcp_app.router.lifespan_context(app.state.mcp_app):
                yield
        finally:
            rules.close()
            app.state.characters.engine.dispose()

    app = FastAPI(title='rpg-characters', version='0.1.0', docs_url='/api/docs',
                  redoc_url=None, openapi_url='/api/openapi.json', lifespan=lifespan)
    app.state.identity = identity
    app.state.rules = rules

    def error(request, status, headers=None, code=None, details=None):
        codes = {401: 'unauthorized', 403: 'forbidden', 404: 'not_found',
                 409: 'version_conflict', 413: 'payload_too_large', 422: 'validation_error', 500: 'internal_error', 503: 'service_unavailable'}
        lang = request.query_params.get('lang', 'en')
        messages = {
            'character_engaged': ('Cette fiche est engagée dans une session.', 'This character is engaged in a session.'),
            'character_assigned': ('Retirez cette fiche de son affectation dans le hub.', 'Remove the character assignment in the hub first.'),
            'character_has_assets': ('Retirez les éléments liés à la campagne avant cette action.', 'Remove campaign-bound assets before this action.'),
            'character_not_attached': ('Cette fiche ne dépend pas d’une campagne.', 'This character is not attached to a campaign.'),
            'character_not_archived': ('Cette fiche n’est pas archivée.', 'This character is not archived.'),
            'campaign_invalid': ('La campagne n’est plus accessible ou compatible.', 'The campaign is no longer accessible or compatible.'),
            'text_only_sheet': ('Cette fiche est en texte seul : aucune mécanique de jeu n’y est disponible.', 'This is a text-only sheet: no game mechanics are available.'),
            'module_sheet': ('Cette fiche suit le module de règles de son édition : cette action de la 5e n’y est pas disponible.', 'This sheet follows its edition’s rules module: this 5e action is not available on it.'),
            'same_campaign': ('Cette fiche appartient déjà à cette campagne.', 'This character already belongs to this campaign.'),
            'continuation_exists': ('Cette fiche a déjà été reprise dans cette campagne.', 'This character was already continued in this campaign.'),
            'progression_mode': ('Le mode de progression de la campagne ne permet pas cette attribution.', 'The campaign progression mode does not allow this award.'),
            'item_taken': ('Cet objet a déjà été pris ou déplacé.', 'This item was already taken or moved.'),
            'insufficient_funds': ('La caisse commune ne contient pas assez de cette monnaie.', 'The party purse does not hold enough of this currency.'),
            'operation_conflict': ('Cette opération a déjà été utilisée avec d’autres paramètres.', 'This operation was already used with different parameters.'),
            'no_pending_level': ('Aucune montée de niveau n’est en attente pour ce personnage.', 'This character has no pending level-up.'),
            'level_up_draft_missing': ('Aucune montée de niveau en cours : reprends l’assistant.', 'No level-up in progress: reopen the assistant.'),
            'level_up_unfinished': ('Termine toutes les étapes avant de valider.', 'Finish every step before confirming.'),
            'level_up_refused': ('Les règles refusent ce choix.', 'The rules refuse this choice.'),
            'use_level_up_assistant': ('Ce personnage monte de niveau avec l’assistant (dé de vie de la campagne).', 'This character levels up with the assistant (campaign Hit Die).'),
        }
        page_error = getattr(request.app.state, 'page_error', None)
        if page_error and 'text/html' in request.headers.get('Accept', '') and not request.url.path.startswith(('/api/', '/mcp')):
            # Une page ouverte par une personne affiche l'erreur dans l'interface, jamais l'enveloppe JSON de l'API.
            return page_error(request, status, headers)
        localized = messages.get(code)
        message = localized[0 if lang == 'fr' else 1] if localized else ('Échec de la requête' if lang == 'fr' else 'Request failed')
        return JSONResponse({'error': {'code': code or codes.get(status, 'bad_request'), 'message': message, 'details': details or []},
                             'request_id': request.state.request_id}, status_code=status, headers=headers)

    @app.middleware('http')
    async def correlated(request, call_next):
        try:
            request_id = str(UUID(request.headers.get('X-Request-ID', '')))
        except ValueError:
            request_id = str(uuid4())
        request.state.request_id = request_id
        context_token = begin(request_id)
        try:
            return await handle(request, call_next, request_id)
        finally:
            CONTEXT.reset(context_token)

    async def handle(request, call_next, request_id):
        start = perf_counter()
        if request.method in ('POST', 'PATCH', 'PUT', 'DELETE'):
            raw = bytearray()
            async for chunk in request.stream():
                raw.extend(chunk)
                if len(raw) > 256 * 1024:
                    response = error(request, 413)
                    response.headers['X-Request-ID'] = request_id
                    response.headers['Cache-Control'] = 'no-store'
                    return response
            request._body = bytes(raw)
            # FastAPI accepts JSON without a media type and application/*+json.
            try:
                value = json.loads(raw)
                pending = [(value, 0)]
                while pending:
                    current, depth = pending.pop()
                    if depth > 32:
                        raise RecursionError()
                    children = current.values() if isinstance(current, dict) else current if isinstance(current, list) else []
                    pending.extend((child, depth + 1) for child in children)
            except RecursionError:
                response = error(request, 422)
                response.headers['X-Request-ID'] = request_id
                response.headers['Cache-Control'] = 'no-store'
                return response
            except (ValueError, UnicodeError):
                pass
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

    @app.exception_handler(LevelUpRefused)
    async def refused(request, exc):
        return error(request, 422, code='level_up_refused', details=exc.errors)

    @app.exception_handler(RulesError)
    async def dependency(request, exc):
        return error(request, 404 if exc.code == 'not_found' else 422 if exc.code == 'unsupported_mechanics' else 503)

    # Page santé (lot 1) : réglages lus à la création, contrôle de la base gardé 10 s.
    version = os.environ.get('RPG_VERSION') or None
    sante_token = os.environ.get('RPG_SANTE_TOKEN', '')
    checked = {'at': None, 'database': None}
    check_lock = threading.Lock()

    def trusted(request):
        given = request.headers.get('X-Sante-Token', '')
        return bool(sante_token) and hmac.compare_digest(given.encode(), sante_token.encode())

    def database():
        with check_lock:
            if checked['at'] is None or monotonic() - checked['at'] >= 10:
                start = perf_counter()
                try:
                    with app.state.characters.engine.connect() as connection:
                        connection.execute(text('SELECT 1'))
                    status = 'ok'
                except Exception:  # aucun texte d'exception dans la réponse
                    status = 'down'
                checked.update(at=monotonic(), database={'status': status, 'latency_ms': int((perf_counter() - start)*1000)})
            return dict(checked['database'])

    @app.get('/healthz', include_in_schema=False)
    def healthz(request: Request):
        dependencies = {'database': database()}
        body = {'status': 'ok' if all(dep['status'] == 'ok' for dep in dependencies.values()) else 'degraded',
                'service': 'rpg-characters', 'version': version, 'started_at': STARTED_AT, 'dependencies': dependencies}
        if trusted(request):
            body['metrics'] = {}
        return body

    @app.get('/healthz/journaux', include_in_schema=False)
    def journaux(request: Request):
        if not trusted(request):
            return error(request, 404)
        try:
            after = int(request.query_params.get('after', '0'))
            limit = int(request.query_params.get('limit', '1000'))
        except ValueError:
            return error(request, 422)
        if after < 0 or not 1 <= limit <= 5000:
            return error(request, 422)
        # Corps déjà sérialisé : pas de jsonable_encoder sur 5 000 lignes.
        return Response(content=JOURNAL.read(after, limit), media_type='application/json')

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
    from rpg_characters.core.access import DependencyUnavailable
    from rpg_characters.core.creation import CreationValidationError
    from rpg_characters.core.character import UnsupportedMechanics
    from rpg_characters.core.history import VersionConflict
    from sqlalchemy.exc import IntegrityError
    from pydantic import ValidationError

    @app.exception_handler(PermissionError)
    async def forbidden(request, exc):
        return error(request, 403)

    @app.exception_handler(LookupError)
    async def missing(request, exc):
        return error(request, 404)

    @app.exception_handler(DependencyUnavailable)
    async def unavailable(request, exc):
        return error(request, 503)

    @app.exception_handler(VersionConflict)
    @app.exception_handler(IntegrityError)
    async def conflict(request, exc):
        # Detail codes only come from owner-checked paths (see archive/detach/restore).
        return error(request, 409, code=exc.code if isinstance(exc, VersionConflict) else None)

    @app.exception_handler(CreationValidationError)
    @app.exception_handler(UnsupportedMechanics)
    @app.exception_handler(ValidationError)
    async def invalid_choices(request, exc):
        return error(request, 422)

    from rpg_characters.api.characters import register_characters
    register_characters(app, settings, rules, access=access_gateway, media_transport=media_transport,
                        hub_transport=hub_transport, experience_rules=experience_rules,
                        inventory_rules=inventory_rules)
    from mcp.server.transport_security import TransportSecuritySettings
    from starlette.routing import Route
    from rpg_characters.mcp.server import create_mcp
    mcp = create_mcp(app)
    allowed_hosts = ['localhost', 'localhost:*', '127.0.0.1', '127.0.0.1:*', '[::1]', '[::1]:*']
    allowed_hosts.extend(value.strip() for value in os.environ.get('CHARACTERS_ALLOWED_HOSTS', '').split(',') if value.strip())
    allowed_origins = ['http://localhost:*', 'http://127.0.0.1:*']
    allowed_origins.extend(value.strip() for value in os.environ.get('CHARACTERS_ALLOWED_ORIGINS', '').split(',') if value.strip())
    mcp_app = mcp.streamable_http_app(json_response=True, stateless_http=True,
        transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
                           allowed_hosts=allowed_hosts, allowed_origins=allowed_origins))
    app.state.mcp, app.state.mcp_app = mcp, mcp_app
    app.router.routes.append(Route('/mcp', endpoint=mcp_app, methods=['GET', 'POST', 'DELETE']))
    from rpg_characters.api.frontend import register_frontend
    register_frontend(app, settings)
    return app
