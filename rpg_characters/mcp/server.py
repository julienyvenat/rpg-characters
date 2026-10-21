"""MCP tools delegate in-process to REST: one validation and authorization path."""
from __future__ import annotations

import json
import os
from time import perf_counter
from typing import Annotated, Literal
from uuid import UUID, uuid4

import httpx
from mcp.server.mcpserver import Context, MCPServer
from mcp.types import CallToolResult, TextContent
from pydantic import Field
from rpg_kit.secrets import read_token_file

from rpg_characters.core.observability import LOGGER

TOOLS = {'service_info', 'list_systems', 'get_character_schema', 'create_character',
         'list_characters', 'list_party', 'get_character', 'get_character_authority', 'set_character_campaign', 'detach_character_campaign', 'archive_character', 'restore_character', 'set_character_portrait', 'update_choices', 'level_up',
         'update_state', 'apply_damage', 'heal', 'spend_slot', 'add_condition', 'rest',
         'check_bonus', 'equip_item', 'get_inventory', 'get_history', 'export_character',
         'operate_ability', 'get_abilities', 'approve_ability_removal',
         'grant_item', 'transfer_item', 'approve_quest_gift'}


def envelope(code, request_id, lang='en'):
    return {'error': {'code': code, 'message': 'Échec de la requête' if lang == 'fr' else 'Request failed',
                      'details': []}, 'request_id': request_id}


def result(payload, failed=False):
    return CallToolResult(content=[TextContent(text=json.dumps(payload, ensure_ascii=False))],
                          structuredContent=payload, isError=failed)


async def normalize_errors(ctx, call_next):
    value = await call_next(ctx)
    parsed = CallToolResult.model_validate(value) if ctx.method == 'tools/call' and isinstance(value, dict) else value
    if ctx.method == 'tools/call' and isinstance(parsed, CallToolResult) and parsed.is_error and parsed.structured_content is None:
        # SDK validation occurs before invoking a tool; never echo its input/error text.
        name = (ctx.params or {}).get('name')
        request = ctx.request
        request_id = getattr(request.state, 'request_id', None) if request is not None else None
        request_id = request_id or str(uuid4())
        arguments = (ctx.params or {}).get('arguments') or {}
        lang = 'fr' if isinstance(arguments, dict) and arguments.get('lang') == 'fr' else 'en'
        code = 'validation_error' if name in TOOLS else 'not_found'
        LOGGER.info('MCP invocation completed', extra={'event': 'mcp_tool', 'request_id': request_id,
                    'tool': name if name in TOOLS else 'unknown', 'status': code, 'duration_ms': 0})
        return result(envelope(code, request_id, lang), True)
    return value


class RestBridge:
    def __init__(self, app, transport):
        self.app, self.transport = app, transport

    @staticmethod
    def request(ctx):
        try:
            return ctx.request_context.request
        except (ValueError, LookupError):
            return None

    def token(self, ctx):
        if self.transport == 'stdio':
            return read_token_file(os.environ.get('RPG_TOKEN_FILE'))
        request = self.request(ctx)
        authorization = request.headers.get('Authorization', '') if request is not None else ''
        scheme, _, token = authorization.partition(' ')
        if scheme.lower() != 'bearer' or not token:
            raise ValueError('Unauthorized')
        return token

    async def invoke(self, ctx, name, method, path, *, body=None, params=None, lang='en', unsupported=False):
        request = self.request(ctx)
        request_id = getattr(request.state, 'request_id', None) if request is not None else None
        request_id = request_id or str(uuid4())
        started = perf_counter()
        code = 'ok'
        try:
            try:
                token = self.token(ctx)
            except Exception:
                code = 'unauthorized'
                return result(envelope(code, request_id, lang), True)
            # This is the same application's ASGI endpoint, never an external HTTP origin.
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app),
                                         base_url='http://localhost', trust_env=False) as client:
                response = await client.request(method, path, json=body if body is not None else None,
                        params={**(params or {}), 'lang': lang},
                        headers={'Authorization': 'Bearer ' + token, 'X-Request-ID': request_id})
            payload = response.json()
            if response.status_code >= 400:
                code = payload.get('error', {}).get('code', 'internal_error')
                return result(payload, True)
            if unsupported:
                code = 'validation_error'
                return result(envelope(code, request_id, lang), True)
            return result(payload)
        except Exception:
            code = 'internal_error'
            return result(envelope(code, request_id, lang), True)
        finally:
            LOGGER.info('MCP invocation completed', extra={'event': 'mcp_tool', 'request_id': request_id,
                        'tool': name, 'status': code, 'duration_ms': round((perf_counter() - started) * 1000, 3)})


def create_mcp(app, *, transport='http'):
    if transport not in ('http', 'stdio'):
        raise ValueError('Invalid transport')
    bridge = RestBridge(app, transport)
    server = MCPServer('rpg-characters', instructions='Fiches PJ autorisées et état persistant. Utilisez expected_version et operation_id pour toute mutation. En campagne, les opérations d’état exigent le rôle courant propriétaire ou MJ humain/service vérifié par le hub et le scope characters:state. Le propriétaire peut progresser avec level_up ; le MJ déclare les repos avec rest. Aucun calcul de combat ou bonus absent du catalogue.', middleware=[normalize_errors])

    @server.tool(description='État public du service ; aucune fiche privée ni opération de jeu.')
    async def service_info(ctx: Context) -> CallToolResult:
        request = bridge.request(ctx)
        request_id = getattr(request.state, 'request_id', None) if request is not None else None
        request_id = request_id or str(uuid4())
        LOGGER.info('MCP invocation completed', extra={'event': 'mcp_tool', 'request_id': request_id,
                    'tool': 'service_info', 'status': 'ok', 'duration_ms': 0})
        return result({'service': 'rpg-characters', 'version': '0.1.0'})

    @server.tool(description='Lister les adaptateurs et capacités revues, attribution incluse. Scope characters:read.')
    async def list_systems(ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'list_systems', 'GET', '/api/v1/systems', lang=lang)

    @server.tool(description='Lire le schéma de création de l’édition explicite ; characters:read.')
    async def get_character_schema(edition: str, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        if edition != 'dnd5e-srd-5.2.1':
            edition = 'unsupported'
        return await bridge.invoke(ctx, 'get_character_schema', 'GET', '/api/v1/systems/' + edition + '/schema', lang=lang)

    @server.tool(description='Créer une fiche privée : body identique au POST REST, expected_version=0, operation_id UUID. Propriétaire humain, characters:write et vérification hub/univers codex ; dépendance absente refusée.')
    async def create_character(body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'create_character', 'POST', '/api/v1/characters', body=body, lang=lang)

    @server.tool(description='Rattacher sa fiche privée à une campagne courante. Corps strict campaign_ref/expected_version/operation_id ; propriétaire humain characters:write. Le détachement a son outil dédié detach_character_campaign.')
    async def set_character_campaign(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'set_character_campaign', 'PATCH', '/api/v1/characters/' + str(ident) + '/campaign', body=body, lang=lang)

    @server.tool(description='Détacher une fiche de sa campagne sous contrôle du verrou de session Hub et des affectations des membres. Propriétaire humain, version et UUID idempotent.')
    async def detach_character_campaign(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'detach_character_campaign', 'POST', '/api/v1/characters/' + str(ident) + '/campaign/detach', body=body, lang=lang)

    @server.tool(description='Archiver logiquement sa fiche, sans perdre l’historique des transferts ; refus si engagée en session, affectée à un membre Hub ou chargée d’actifs de campagne (objets/capacités Codex, objets marqués). Propriétaire, version et UUID idempotent.')
    async def archive_character(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'archive_character', 'DELETE', '/api/v1/characters/' + str(ident), body=body, lang=lang)

    @server.tool(description='Restaurer sa fiche archivée (annule archive_character) ; la retrouver via list_characters archived=only. Propriétaire humain seul, version et UUID idempotent. Fiche de campagne : refus 409/503 si la campagne n’existe plus, si vous n’en êtes plus membre ou si la fiche est engagée/affectée. Option du corps detach_if_campaign_invalid=true (explicite, défaut false) : si le Hub répond explicitement campagne absente, propriétaire non membre ou campagne incohérente, la fiche est restaurée détachée (privée) ; jamais sur simple panne (503) ni si engagée/affectée ou chargée d’objets/capacités Codex (409).')
    async def restore_character(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'restore_character', 'POST', '/api/v1/characters/' + str(ident) + '/restore', body=body, lang=lang)

    @server.tool(description='Associer un portrait media possédé à sa fiche ; body strict asset_ref/expected_version/operation_id. Preuve media et contrôle de version requis.')
    async def set_character_portrait(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'set_character_portrait', 'PATCH', '/api/v1/characters/' + str(ident) + '/portrait', body=body, lang=lang)

    @server.tool(description='Lister seulement les fiches visibles ; projection publique des autres joueurs avant total/pagination. characters:read. archived=only : vos propres fiches archivées (propriétaire humain seul), résumé avec version pour restore_character.')
    async def list_characters(ctx: Context, campaign_ref: str | None = None, universe_ref: str | None = None,
                              archived: Literal['exclude', 'only'] = 'exclude',
                              limit: Annotated[int, Field(strict=True, ge=1, le=200)] = 50,
                              offset: Annotated[int, Field(strict=True, ge=0)] = 0,
                              lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        params = {'limit': limit, 'offset': offset}
        if campaign_ref is not None: params['campaign_ref'] = campaign_ref
        if universe_ref is not None: params['universe_ref'] = universe_ref
        if archived != 'exclude': params['archived'] = archived
        return await bridge.invoke(ctx, 'list_characters', 'GET', '/api/v1/characters', params=params, lang=lang)

    @server.tool(description='Lire le groupe d’une campagne explicite, membership courant et projection publique contrôlés ; characters:read. Le total ne révèle aucune fiche invisible.')
    async def list_party(campaign_ref: str, ctx: Context,
                         limit: Annotated[int, Field(strict=True, ge=1, le=200)] = 50,
                         offset: Annotated[int, Field(strict=True, ge=0)] = 0,
                         lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'list_party', 'GET', '/api/v1/characters',
                                   params={'campaign_ref': campaign_ref, 'limit': limit, 'offset': offset}, lang=lang)

    @server.tool(description='Lire une fiche par UUID ; propriétaire/MJ complet, joueur tiers public, invisible 404. characters:read.')
    async def get_character(ident: UUID, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'get_character', 'GET', '/api/v1/characters/' + str(ident), lang=lang)

    @server.tool(description='Lire les métadonnées d’autorité courantes, sans état ni catalogue ; lecture complète requise. characters:read.')
    async def get_character_authority(ident: UUID, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'get_character_authority', 'GET', '/api/v1/characters/' + str(ident) + '/authority', lang=lang)

    @server.tool(description='Remplacer les choix avant progression/état ; propriétaire humain characters:write. body REST strict, expected_version/operation_id ; retry autorisé après contrôle hub live.')
    async def update_choices(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'update_choices', 'PATCH', '/api/v1/characters/' + str(ident) + '/choices', body=body, lang=lang)

    @server.tool(description='Avancer d’un niveau avec choix validés du catalogue épinglé ; propriétaire humain characters:write. body REST expected_version/operation_id/change.')
    async def level_up(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'level_up', 'POST', '/api/v1/characters/' + str(ident) + '/level-up', body=body, lang=lang)

    @server.tool(description='Appliquer une opération d’état contrôlée, body identique REST. characters:state ; initialisation exige aussi characters:write. Aucune donnée d’état libre ni grant arbitraire.')
    async def update_state(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'update_state', 'POST', '/api/v1/characters/' + str(ident) + '/state', body=body, lang=lang)

    async def state_call(ctx, name, ident, expected_version, operation_id, kind, lang, **fields):
        return await bridge.invoke(ctx, name, 'POST', '/api/v1/characters/' + str(ident) + '/state',
                body={'kind': kind, 'expected_version': expected_version, 'operation_id': str(operation_id), **fields}, lang=lang)

    @server.tool(description='Appliquer une quantité positive de dégâts déjà arbitrés, PV temporaires absorbés par le core ; ne calcule pas un combat. characters:state, version et UUID idempotent obligatoires.')
    async def apply_damage(ident: UUID, amount: Annotated[int, Field(strict=True, ge=1, le=1000000)],
                           expected_version: Annotated[int, Field(strict=True, ge=1)], operation_id: UUID,
                           ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await state_call(ctx, 'apply_damage', ident, expected_version, operation_id, 'damage', lang, amount=amount)

    @server.tool(description='Soigner une quantité positive arbitrée, plafonnée par les maxima validés ; characters:state. Même UUID/payload restitue le receipt sans double soin.')
    async def heal(ident: UUID, amount: Annotated[int, Field(strict=True, ge=1, le=1000000)],
                   expected_version: Annotated[int, Field(strict=True, ge=1)], operation_id: UUID,
                   ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await state_call(ctx, 'heal', ident, expected_version, operation_id, 'heal', lang, amount=amount)

    @server.tool(description='Dépenser un emplacement disponible spellcasting/pact de niveau 1..9, sans lancer le sort ni appliquer ses effets ; characters:state.')
    async def spend_slot(ident: UUID, pool: Literal['spellcasting', 'pact'],
                         level: Annotated[int, Field(strict=True, ge=1, le=9)],
                         expected_version: Annotated[int, Field(strict=True, ge=1)], operation_id: UUID,
                         ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await state_call(ctx, 'spend_slot', ident, expected_version, operation_id, 'spend_slot', lang, pool=pool, level=level)

    @server.tool(description='Ajouter une condition référencée et connue du catalogue, sans exécuter ses effets de combat ; characters:state.')
    async def add_condition(ident: UUID, ref: str, expected_version: Annotated[int, Field(strict=True, ge=1)],
                            operation_id: UUID, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await state_call(ctx, 'add_condition', ident, expected_version, operation_id, 'add_condition', lang, ref=ref)

    @server.tool(description='Déclarer un repos court/long : réservé au MJ de la campagne (humain ou service MJ), jamais au joueur. Le MJ fournit started_at/ended_at (secondes de jeu), initial_hp, sleep_seconds et au besoin light_activity_seconds, interruptions, resumed ; characters génère l’identifiant, valide contre les règles épinglées et journalise la déclaration comme preuve serveur. characters:state, version et UUID idempotent obligatoires.')
    async def rest(ident: UUID, kind: Literal['short', 'long'], expected_version: Annotated[int, Field(strict=True, ge=1)],
                   operation_id: UUID, started_at: float, ended_at: float,
                   initial_hp: Annotated[int, Field(strict=True, ge=0)],
                   sleep_seconds: Annotated[int, Field(strict=True, ge=0)],
                   ctx: Context, light_activity_seconds: Annotated[int, Field(strict=True, ge=0)] = 0,
                   interruptions: list[str] | None = None, resumed: bool = False,
                   lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body = {'kind': kind, 'expected_version': expected_version, 'operation_id': str(operation_id),
                'started_at': started_at, 'ended_at': ended_at, 'initial_hp': initial_hp,
                'sleep_seconds': sleep_seconds, 'light_activity_seconds': light_activity_seconds,
                'interruptions': interruptions or [], 'resumed': resumed}
        return await bridge.invoke(ctx, 'rest', 'POST', '/api/v1/characters/' + str(ident) + '/rest', body=body, lang=lang)

    @server.tool(description='Modificateur d’un jet, calculé depuis le catalogue rules épinglé de la fiche (propriétaire/MJ, characters:read). check : ability/<caractéristique>, save/<caractéristique>, initiative. Les compétences (skill/<nom>) et tout effet non modélisé renvoient bonus=null avec la raison dans unavailable ; aucun bonus estimé.')
    async def check_bonus(ident: UUID, check: str, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'check_bonus', 'GET', '/api/v1/characters/' + str(ident) + '/check-bonus',
                                   params={'check': check}, lang=lang)

    @server.tool(description='Équiper/déséquiper un item connu de l’inventaire ; propriétaire characters:write. body REST kind=equip avec ref/equipped/version/operation_id.')
    async def equip_item(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'equip_item', 'POST', '/api/v1/characters/' + str(ident) + '/inventory/operations', body=body, lang=lang)

    @server.tool(description='Lire l’inventaire privé paginé, propriétaire/MJ seulement ; characters:read.')
    async def get_inventory(ident: UUID, ctx: Context, limit: Annotated[int, Field(strict=True, ge=1, le=200)] = 50,
                            offset: Annotated[int, Field(strict=True, ge=0)] = 0, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'get_inventory', 'GET', '/api/v1/characters/' + str(ident) + '/inventory',
                                   params={'limit': limit, 'offset': offset}, lang=lang)

    @server.tool(description='Octroyer, utiliser, retirer ou restaurer une capacité. Corps REST strict kind/ref/version/operation_id ; octroi/restauration MJ avec characters:grant, retrait confirmé par le propriétaire, usage characters:state.')
    async def operate_ability(ident: UUID, body: dict, ctx: Context,
                              lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'operate_ability', 'POST', '/api/v1/characters/' + str(ident) + '/abilities/operations', body=body, lang=lang)

    @server.tool(description='Lire les capacités privées et leurs charges, propriétaire ou MJ, characters:read.')
    async def get_abilities(ident: UUID, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'get_abilities', 'GET', '/api/v1/characters/' + str(ident) + '/abilities', lang=lang)

    @server.tool(description='Confirmer un retrait de capacité par le propriétaire ou voter en tant que joueur actif. Corps strict ref/expected_version/operation_id ; aucun service ne vote pour un humain.')
    async def approve_ability_removal(ident: UUID, body: dict, ctx: Context,
                                      lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'approve_ability_removal', 'POST',
                                   '/api/v1/characters/' + str(ident) + '/abilities/removal-approvals', body=body, lang=lang)

    @server.tool(description='Octroyer ou confisquer un objet, avec binding/instance_id pour quest ou bound. MJ characters:grant et motif requis.')
    async def grant_item(ident: UUID, body: dict, ctx: Context,
                         lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'grant_item', 'POST', '/api/v1/characters/' + str(ident) + '/inventory/grants', body=body, lang=lang)

    @server.tool(description='Don immédiat entre deux fiches de la même campagne ou transfert forcé MJ ; versions CAS des deux fiches et operation_id UUID requis.')
    async def transfer_item(ident: UUID, body: dict, ctx: Context,
                            lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'transfer_item', 'POST', '/api/v1/characters/' + str(ident) + '/inventory/transfers', body=body, lang=lang)

    @server.tool(description='Approuver à l’avance un don immédiat d’objet quest précis ; MJ humain characters:grant, mêmes versions et UUID que le futur don.')
    async def approve_quest_gift(ident: UUID, body: dict, ctx: Context,
                                 lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'approve_quest_gift', 'POST',
                                   '/api/v1/characters/' + str(ident) + '/inventory/quest-gift-approvals', body=body, lang=lang)

    @server.tool(description='Lire le journal privé append-only paginé, propriétaire/MJ seulement ; characters:read.')
    async def get_history(ident: UUID, ctx: Context, limit: Annotated[int, Field(strict=True, ge=1, le=200)] = 50,
                          offset: Annotated[int, Field(strict=True, ge=0)] = 0, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'get_history', 'GET', '/api/v1/characters/' + str(ident) + '/history',
                                   params={'limit': limit, 'offset': offset}, lang=lang)

    @server.tool(description='Exporter la fiche JSON versionnée et attribuée ; propriétaire/MJ et characters:read, jamais projection publique.')
    async def export_character(ident: UUID, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'export_character', 'GET', '/api/v1/characters/' + str(ident) + '/export', lang=lang)

    return server
