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

from rpg_characters.core.observability import CONTEXT, LOGGER, begin

TOOLS = {'service_info', 'get_rules_context', 'apply_rules_effects', 'list_systems', 'get_character_schema', 'create_character',
         'list_characters', 'list_party', 'get_character', 'get_character_authority', 'set_character_campaign', 'detach_character_campaign', 'archive_character', 'restore_character', 'continue_character', 'set_character_portrait', 'update_choices', 'level_up',
         'cancel_level_up', 'suggest_level_up',
         'update_state', 'apply_damage', 'heal', 'spend_slot', 'add_condition', 'rest',
         'check_bonus', 'equip_item', 'get_inventory', 'get_history', 'export_character',
         'operate_ability', 'get_abilities', 'approve_ability_removal',
         'grant_item', 'transfer_item', 'approve_quest_gift',
         'propose_change', 'list_proposals', 'decide_proposal', 'add_character_note', 'list_character_notes', 'roll_check', 'list_roll_options',
         'get_campaign_progression', 'award_xp', 'award_milestone', 'decide_milestone', 'cancel_award',
         'get_party_inventory', 'prepare_loot', 'set_loot_found', 'share_loot', 'move_party_item', 'change_party_purse',
         'set_bag_carrier', 'identify_party_item', 'use_party_item', 'get_character_load', 'trade_with_merchant',
         'list_notebook', 'read_group_notebook', 'get_notebook_entry', 'add_notebook_entry', 'record_notebook_entry',
         'update_notebook_entry', 'delete_notebook_entry', 'save_notebook_draft', 'get_notebook_drafts'}

CampaignSlug = Annotated[str, Field(pattern=r'^[a-z0-9]+(?:-[a-z0-9]+)*$', max_length=64)]
MapRef = Annotated[str | None, Field(max_length=200, description='Épingles d’une carte seulement (codex:map/<slug>).')]
PinArg = Annotated[dict | None, Field(description='Épingle de carte d’une entrée « place » : '
                                                  '{map: codex:map/<slug>, x, y} en fractions 0..1.')]


def envelope(code, request_id, lang='en'):
    return {'error': {'code': code, 'message': 'Échec de la requête' if lang == 'fr' else 'Request failed',
                      'details': []}, 'request_id': request_id}


def action(request):
    """Own action context per tool call: the HTTP request id, or a fresh UUID in stdio (one id per invocation)."""
    request_id = getattr(request.state, 'request_id', None) if request is not None else None
    request_id = request_id or str(uuid4())
    return request_id, begin(request_id)


def result(payload, failed=False):
    return CallToolResult(content=[TextContent(text=json.dumps(payload, ensure_ascii=False))],
                          structuredContent=payload, isError=failed)


async def normalize_errors(ctx, call_next):
    value = await call_next(ctx)
    parsed = CallToolResult.model_validate(value) if ctx.method == 'tools/call' and isinstance(value, dict) else value
    if ctx.method == 'tools/call' and isinstance(parsed, CallToolResult) and parsed.is_error and parsed.structured_content is None:
        # SDK validation occurs before invoking a tool; never echo its input/error text.
        name = (ctx.params or {}).get('name')
        request_id, context_token = action(ctx.request)
        arguments = (ctx.params or {}).get('arguments') or {}
        lang = 'fr' if isinstance(arguments, dict) and arguments.get('lang') == 'fr' else 'en'
        code = 'validation_error' if name in TOOLS else 'not_found'
        LOGGER.info('MCP invocation completed', extra={'event': 'mcp_tool', 'request_id': request_id,
                    'tool': name if name in TOOLS else 'unknown', 'status': code, 'duration_ms': 0})
        CONTEXT.reset(context_token)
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
        request_id, context_token = action(self.request(ctx))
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
            CONTEXT.reset(context_token)


def create_mcp(app, *, transport='http'):
    if transport not in ('http', 'stdio'):
        raise ValueError('Invalid transport')
    bridge = RestBridge(app, transport)
    server = MCPServer('rpg-characters', instructions='Fiches PJ autorisées et état persistant. Utilisez expected_version et operation_id pour toute mutation. En campagne, les opérations d’état exigent le rôle courant propriétaire ou MJ humain/service vérifié par le hub et le scope characters:state. Le propriétaire peut progresser avec level_up ; le MJ attribue XP (award_xp) ou jalons (award_milestone), partagés par le groupe, et get_campaign_progression montre XP, montée en attente et journal ; le MJ déclare les repos avec rest. Pour un changement que le joueur doit confirmer (PV, objet donné…), le MJ utilise propose_change ; le joueur accepte ou répond « déjà fait ». Aucun calcul de combat ou bonus absent du catalogue.', middleware=[normalize_errors])

    @server.tool(description='État public du service ; aucune fiche privée ni opération de jeu.')
    async def service_info(ctx: Context) -> CallToolResult:
        request_id, context_token = action(bridge.request(ctx))
        LOGGER.info('MCP invocation completed', extra={'event': 'mcp_tool', 'request_id': request_id,
                    'tool': 'service_info', 'status': 'ok', 'duration_ms': 0})
        CONTEXT.reset(context_token)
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

    @server.tool(description='Reprendre sa fiche dans une autre campagne du même univers : crée une NOUVELLE fiche (même propriétaire, progression conservée, état à initialiser, continued_from). Corps strict campaign_ref/expected_version/operation_id ; propriétaire humain characters:write.')
    async def continue_character(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'continue_character', 'POST', '/api/v1/characters/' + str(ident) + '/continuations', body=body, lang=lang)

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

    @server.tool(description="MJ humain de la campagne (characters:state) : annuler la dernière montée de niveau d'une fiche, qui revient à son niveau précédent ; le joueur la refait avec l'assistant. body REST {expected_version, operation_id, reason}.")
    async def cancel_level_up(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'cancel_level_up', 'POST', '/api/v1/characters/' + str(ident) + '/level-up/cancel', body=body, lang=lang)

    @server.tool(description="Joueur propriétaire (characters:write) : suggestion de l'IA pour l'étape en cours de l'assistant de montée de niveau (ex. « quel sort pour un soigneur ? »), limitée aux choix valides publiés par le moteur de règles. body {question}.")
    async def suggest_level_up(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'suggest_level_up', 'POST', '/api/v1/characters/' + str(ident) + '/level-up/assistant/suggestion', body=body, lang=lang)

    @server.tool(description='Appliquer une opération d’état contrôlée, body identique REST. characters:state ; initialisation exige aussi characters:write. Aucune donnée d’état libre ni grant arbitraire.')
    async def update_state(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'update_state', 'POST', '/api/v1/characters/' + str(ident) + '/state', body=body, lang=lang)

    @server.tool(description='Lire l’extrait de fiche envoyé à rpg-rules avec chaque résolution (caractéristiques, maîtrises, classes, emplacements restants, pacte, manifestations, sorts préparés, inventaire, PV). Lecture complète requise, characters:read.')
    async def get_rules_context(ident: UUID, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'get_rules_context', 'GET', '/api/v1/characters/' + str(ident) + '/rules-context', lang=lang)

    @server.tool(description='Appliquer la part de la fiche d’une résolution rpg-rules : briques resource.spend (emplacement de sort ou de pacte) et item.consume (seulement avec confirmed=true, après confirmation du joueur). body = {expected_version, operation_id, effects, confirmed}. characters:state, idempotent.')
    async def apply_rules_effects(ident: UUID, body: dict, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'apply_rules_effects', 'POST', '/api/v1/characters/' + str(ident) + '/rules-effects', body=body, lang=lang)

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

    @server.tool(description='Modificateur d’un jet, calculé depuis le catalogue rules épinglé de la fiche (propriétaire/MJ, characters:read). check : ability/<caractéristique>, save/<caractéristique>, skill/<compétence>, initiative. Tout effet non modélisé renvoie bonus=null avec la raison dans unavailable ; aucun bonus estimé.')
    async def check_bonus(ident: UUID, check: str, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'check_bonus', 'GET', '/api/v1/characters/' + str(ident) + '/check-bonus',
                                   params={'check': check}, lang=lang)

    @server.tool(description='MJ de la campagne (humain ou service, characters:state) : proposer une modification au joueur propriétaire, sans rien appliquer. change = opération d’état sans version ni operation_id, kind parmi damage/heal/temporary_hp (amount), add_condition/remove_condition (ref), add_item/remove_item (ref équipement, quantity). message facultatif (≤ 500). operation_id UUID idempotent.')
    async def propose_change(ident: UUID, operation_id: UUID, change: dict, ctx: Context, message: str = '',
                             lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'propose_change', 'POST', '/api/v1/characters/' + str(ident) + '/proposals',
                                   body={'operation_id': str(operation_id), 'change': change, 'message': message}, lang=lang)

    @server.tool(description="Progression du groupe d'une campagne (membre, characters:read) : mode XP ou jalons, XP et montée de niveau en attente de chaque personnage, journal des attributions. campaign = identifiant sans le préfixe campaign/.")
    async def get_campaign_progression(campaign: CampaignSlug, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'get_campaign_progression', 'GET', '/api/v1/campaigns/' + campaign + '/progression', lang=lang)

    @server.tool(description="MJ (humain ou IA, characters:state) : attribuer l'XP d'un combat (source=encounter, creatures=[{monster: 'monster/<slug>' ou cr, count}], calculée par le moteur de règles) ou de l'XP à la main (source=manual, amount = total). L'XP est partagée entre les personnages de la campagne ; les absents la reçoivent sauf si la campagne l'exclut (session_ref ou present_character_ids désignent les présents). Mode XP uniquement.")
    async def award_xp(campaign: CampaignSlug, operation_id: UUID, source: Literal['encounter', 'manual'], reason: str,
                       ctx: Context, creatures: list[dict] | None = None,
                       amount: Annotated[int, Field(strict=True, ge=1)] | None = None, session_ref: str | None = None,
                       present_character_ids: list[str] | None = None, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body = {'operation_id': str(operation_id), 'source': source, 'reason': reason}
        for key, value in (('creatures', creatures), ('amount', amount), ('session_ref', session_ref),
                           ('present_character_ids', present_character_ids)):
            if value is not None: body[key] = value
        return await bridge.invoke(ctx, 'award_xp', 'POST', '/api/v1/campaigns/' + campaign + '/xp-awards', body=body, lang=lang)

    @server.tool(description="MJ (characters:state), mode jalons : déclarer un jalon atteint (fin de chapitre, objectif ; milestone_ref = codex:scenario/<slug>#<jalon>). Le MJ humain le valide directement ; le MJ IA le propose et le MJ humain décide (decide_milestone), sauf campagne sans MJ humain. Un jalon validé met une montée de niveau en attente pour tous.")
    async def award_milestone(campaign: CampaignSlug, operation_id: UUID, title: str, ctx: Context, reason: str = '',
                              milestone_ref: str | None = None, session_ref: str | None = None,
                              present_character_ids: list[str] | None = None, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body = {'operation_id': str(operation_id), 'title': title, 'reason': reason}
        for key, value in (('milestone_ref', milestone_ref), ('session_ref', session_ref),
                           ('present_character_ids', present_character_ids)):
            if value is not None: body[key] = value
        return await bridge.invoke(ctx, 'award_milestone', 'POST', '/api/v1/campaigns/' + campaign + '/milestones', body=body, lang=lang)

    @server.tool(description='MJ humain : valider (validate) ou rejeter (reject) un jalon proposé par le MJ IA.')
    async def decide_milestone(campaign: CampaignSlug, award: UUID, decision: Literal['validate', 'reject'], operation_id: UUID,
                               ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'decide_milestone', 'POST', '/api/v1/campaigns/' + campaign + '/awards/' + str(award) + '/decision',
                                   body={'operation_id': str(operation_id), 'decision': decision}, lang=lang)

    @server.tool(description='MJ humain : annuler une attribution d’XP ou un jalon appliqué ; elle reste au journal, marquée annulée.')
    async def cancel_award(campaign: CampaignSlug, award: UUID, operation_id: UUID, ctx: Context,
                           lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'cancel_award', 'POST', '/api/v1/campaigns/' + campaign + '/awards/' + str(award) + '/cancel',
                                   body={'operation_id': str(operation_id)}, lang=lang)

    @server.tool(description="Butin et inventaire de groupe (membre, characters:read) : sac commun et son porteur, caisse commune par monnaie, butins trouvés, objets portés, journal des mouvements. Un joueur ne voit ni les butins préparés ni les propriétés d'un objet inconnu.")
    async def get_party_inventory(campaign: CampaignSlug, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'get_party_inventory', 'GET', '/api/v1/campaigns/' + campaign + '/inventory', lang=lang)

    @server.tool(description="MJ (characters:state) : préparer (status=prepared, caché des joueurs) ou poser (found) un butin. items=[{name, description, quantity, weight_lb, price: {gp: 10}, identified, properties}] ou {ref: 'rules:equipment/<slug>'} (nom, poids et prix lus dans le moteur de règles) ; coins={gp: 30}. Un objet inconnu (identified=false) garde ses properties côté serveur ; properties.on_use = {consumable, effects} pour un objet utilisable ; properties.rarity et identify_dc servent à l'identification.")
    async def prepare_loot(campaign: CampaignSlug, operation_id: UUID, title: str, ctx: Context,
                           status: Literal['prepared', 'found'] = 'prepared', items: list[dict] | None = None,
                           coins: dict[str, int] | None = None, source_ref: str | None = None,
                           lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body = {'operation_id': str(operation_id), 'title': title, 'status': status, 'items': items or [], 'coins': coins or {}}
        if source_ref is not None: body['source_ref'] = source_ref
        return await bridge.invoke(ctx, 'prepare_loot', 'POST', '/api/v1/campaigns/' + campaign + '/loot', body=body, lang=lang)

    @server.tool(description='MJ : le butin préparé est trouvé et devient visible des joueurs. loot = identifiant sans le préfixe loot/.')
    async def set_loot_found(campaign: CampaignSlug, loot: UUID, operation_id: UUID, ctx: Context,
                             lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'set_loot_found', 'POST', '/api/v1/campaigns/' + campaign + '/loot/' + str(loot) + '/found',
                                   body={'operation_id': str(operation_id)}, lang=lang)

    @server.tool(description='Partager un butin trouvé : ce qui reste va au sac commun, les pièces à la caisse commune.')
    async def share_loot(campaign: CampaignSlug, loot: UUID, operation_id: UUID, ctx: Context,
                         lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'share_loot', 'POST', '/api/v1/campaigns/' + campaign + '/loot/' + str(loot) + '/share',
                                   body={'operation_id': str(operation_id)}, lang=lang)

    @server.tool(description="Prendre, déposer ou donner un objet (item_id = party-item/<uuid>, to = party ou character/<uuid>, quantity pour une partie de la pile). Un joueur prend dans le sac commun ou un butin trouvé et ne déplace que vers le sac ou son personnage. Si l'ajout fait dépasser un palier de charge, la réponse avertit (applied=false) et rien ne bouge sans confirm_over_capacity=true.")
    async def move_party_item(campaign: CampaignSlug, operation_id: UUID, item_id: str, to: str, ctx: Context,
                              quantity: Annotated[int, Field(strict=True, ge=1)] | None = None,
                              confirm_over_capacity: bool = False, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body = {'operation_id': str(operation_id), 'item_id': item_id, 'to': to, 'confirm_over_capacity': confirm_over_capacity}
        if quantity is not None: body['quantity'] = quantity
        return await bridge.invoke(ctx, 'move_party_item', 'POST', '/api/v1/campaigns/' + campaign + '/inventory/moves', body=body, lang=lang)

    @server.tool(description="MJ ou MJ IA : achat (side=buy, item={ref: 'rules:equipment/<slug>'} ou {name, weight_lb, price}, to = qui le reçoit) ou vente (side=sell, item_id d'un objet du groupe, quantity) chez un marchand, au prix déjà fixé price_cp (moteur de règles, marchandage ou prix du MJ). payer = party (caisse commune) ou character/<uuid> (sa bourse). Les pièces données et la monnaie viennent du moteur de règles ; bourse, objet et journal changent ensemble.")
    async def trade_with_merchant(campaign: CampaignSlug, operation_id: UUID, side: Literal['buy', 'sell'], payer: str,
                                  price_cp: Annotated[int, Field(strict=True, ge=0)], merchant: str, ctx: Context,
                                  item: dict | None = None, to: str | None = None, item_id: str | None = None,
                                  quantity: Annotated[int, Field(strict=True, ge=1)] | None = None,
                                  character_id: str | None = None, merchant_ref: str | None = None,
                                  from_holder: str | None = None,
                                  lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body = {'operation_id': str(operation_id), 'side': side, 'payer': payer, 'price_cp': price_cp, 'merchant': merchant}
        for key, value in (('item', item), ('to', to), ('item_id', item_id), ('quantity', quantity),
                           ('character_id', character_id), ('merchant_ref', merchant_ref), ('from_holder', from_holder)):
            if value is not None: body[key] = value
        return await bridge.invoke(ctx, 'trade_with_merchant', 'POST', '/api/v1/campaigns/' + campaign + '/inventory/trades', body=body, lang=lang)

    @server.tool(description='Caisse commune : ajouter (amount > 0) ou retirer (amount < 0) un montant d’une monnaie (gp, sp…) ; jamais en dessous de zéro. character_id : pour qui la caisse paie ; transfer=true : l’argent passe entre la caisse et la bourse de ce personnage (part versée, dépôt).')
    async def change_party_purse(campaign: CampaignSlug, operation_id: UUID, currency: str,
                                 amount: Annotated[int, Field(strict=True)], ctx: Context, reason: str = '',
                                 character_id: str | None = None, transfer: bool = False,
                                 lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body = {'operation_id': str(operation_id), 'currency': currency, 'amount': amount, 'reason': reason}
        if character_id is not None: body['character_id'] = character_id
        if transfer: body['transfer'] = True
        return await bridge.invoke(ctx, 'change_party_purse', 'POST', '/api/v1/campaigns/' + campaign + '/purse', body=body, lang=lang)

    @server.tool(description="Porteur du sac commun : kind=character (character_id, son propre personnage pour un joueur), mount (ref = rules:equipment/<monture>, capacité lue dans le moteur de règles ; ou, MJ seulement, name et carrying_capacity_lb) ou none. Sa charge compte le poids du sac.")
    async def set_bag_carrier(campaign: CampaignSlug, operation_id: UUID, kind: Literal['character', 'mount', 'none'],
                              ctx: Context, character_id: str | None = None, ref: str | None = None, name: str | None = None,
                              carrying_capacity_lb: float | None = None, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body = {'operation_id': str(operation_id), 'kind': kind}
        for key, value in (('character_id', character_id), ('ref', ref), ('name', name), ('carrying_capacity_lb', carrying_capacity_lb)):
            if value is not None: body[key] = value
        return await bridge.invoke(ctx, 'set_bag_carrier', 'PUT', '/api/v1/campaigns/' + campaign + '/inventory/carrier', body=body, lang=lang)

    @server.tool(description="Identifier un objet inconnu (item = uuid sans le préfixe party-item/), tenu par son personnage ou dans le sac commun pour un joueur : method spell (Identification préparée ; ritual=true, sinon un emplacement de niveau 1 est dépensé, expected_version de la fiche), arcana_check (rolls=[{id, dice}] après roll_required), study (faits short_rest_completed, physical_contact attestés par le MJ) ou merchant. Le moteur de règles tranche ; le MJ peut confirmer lui-même (gm_confirmed=true). L'objet garde qui l'a identifié.")
    async def identify_party_item(campaign: CampaignSlug, item: UUID, operation_id: UUID,
                                  method: Literal['spell', 'study', 'arcana_check', 'merchant'], ctx: Context,
                                  character_id: str | None = None, facts: dict[str, bool] | None = None,
                                  rolls: list[dict] | None = None, dc: int | None = None, gm_confirmed: bool = False,
                                  ritual: bool = False, expected_version: int | None = None,
                                  lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body = {'operation_id': str(operation_id), 'method': method, 'facts': facts or {}, 'rolls': rolls or [],
                'gm_confirmed': gm_confirmed, 'ritual': ritual}
        for key, value in (('character_id', character_id), ('dc', dc), ('expected_version', expected_version)):
            if value is not None: body[key] = value
        return await bridge.invoke(ctx, 'identify_party_item', 'POST', '/api/v1/campaigns/' + campaign + '/party-items/' + str(item) + '/identification', body=body, lang=lang)

    @server.tool(description="Utiliser un objet porté par le personnage, même inconnu : ses effets s'appliquent à la fiche (expected_version de la fiche) sans que ses propriétés soient montrées.")
    async def use_party_item(campaign: CampaignSlug, item: UUID, operation_id: UUID, character_id: str,
                             expected_version: Annotated[int, Field(strict=True, ge=1)], ctx: Context,
                             lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'use_party_item', 'POST', '/api/v1/campaigns/' + campaign + '/party-items/' + str(item) + '/use',
                                   body={'operation_id': str(operation_id), 'character_id': character_id,
                                         'expected_version': expected_version}, lang=lang)

    @server.tool(description='Charge transportée d’un personnage : poids porté, capacité, palier et Vitesse imposée, calculés par le moteur de règles.')
    async def get_character_load(ident: UUID, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'get_character_load', 'GET', '/api/v1/characters/' + str(ident) + '/load', lang=lang)

    @server.tool(description='Lire les propositions du MJ sur une fiche (propriétaire/MJ, characters:read), filtrables par statut pending/applied/already_done/rejected/failed ; un nouveau portrait proposé n’est détaillé qu’au propriétaire.')
    async def list_proposals(ident: UUID, ctx: Context,
                             status: Literal['pending', 'applied', 'already_done', 'rejected', 'failed'] | None = None,
                             limit: Annotated[int, Field(strict=True, ge=1, le=200)] = 50,
                             offset: Annotated[int, Field(strict=True, ge=0)] = 0,
                             lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        params = {'limit': limit, 'offset': offset}
        if status is not None: params['status'] = status
        return await bridge.invoke(ctx, 'list_proposals', 'GET', '/api/v1/characters/' + str(ident) + '/proposals', params=params, lang=lang)

    @server.tool(description='Joueur propriétaire (characters:state) : accept applique la proposition (expected_version obligatoire), already_done la clôt sans l’appliquer (déjà fait à la main), reject la refuse. Même operation_id et même décision restituent le résultat ; toute autre décision sur une proposition close est refusée (409).')
    async def decide_proposal(ident: UUID, proposal: UUID, decision: Literal['accept', 'already_done', 'reject'],
                              operation_id: UUID, ctx: Context,
                              expected_version: Annotated[int, Field(strict=True, ge=1)] | None = None,
                              lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body = {'operation_id': str(operation_id), 'decision': decision}
        if expected_version is not None: body['expected_version'] = expected_version
        return await bridge.invoke(ctx, 'decide_proposal', 'POST', '/api/v1/characters/' + str(ident) + '/proposals/' + str(proposal) + '/decision',
                                   body=body, lang=lang)

    @server.tool(description='MJ de la campagne (characters:state) : ajouter une information à l’onglet Histoire. visibility private (joueur propriétaire seul, affichée en violet) ou party (aussi lisible des autres joueurs de la campagne). operation_id UUID idempotent.')
    async def add_character_note(ident: UUID, operation_id: UUID, title: str, body: str, ctx: Context,
                                 visibility: Literal['private', 'party'] = 'private',
                                 lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'add_character_note', 'POST', '/api/v1/characters/' + str(ident) + '/notes',
                                   body={'operation_id': str(operation_id), 'title': title, 'body': body,
                                         'visibility': visibility}, lang=lang)

    @server.tool(description='Lire les informations données par le MJ : propriétaire/MJ toutes, autre joueur de la campagne seulement party ; characters:read.')
    async def list_character_notes(ident: UUID, ctx: Context, limit: Annotated[int, Field(strict=True, ge=1, le=200)] = 50,
                                   offset: Annotated[int, Field(strict=True, ge=0)] = 0,
                                   lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'list_character_notes', 'GET', '/api/v1/characters/' + str(ident) + '/notes',
                                   params={'limit': limit, 'offset': offset}, lang=lang)

    def notebook_query(q, kind, limit, offset, pin_map=None):
        return {'limit': limit, 'offset': offset, **({'q': q} if q else {}), **({'kind': kind} if kind else {}),
                **({'map': pin_map} if pin_map else {})}


    @server.tool(description="Carnet du joueur (joueur propriétaire seulement, characters:read) : ses entrées et celles qu'un autre joueur lui a partagées. q cherche des mots sans casse ni accents ; kind filtre (note, npc, place, quest, item, document) ; map garde les épingles d'une carte. MJ et MJ IA : not_found, ils ne lisent pas les carnets privés.")
    async def list_notebook(ident: UUID, ctx: Context, q: Annotated[str, Field(max_length=200)] = '',
                            kind: Literal['note', 'npc', 'place', 'quest', 'item', 'document'] | None = None,
                            map: MapRef = None,
                            limit: Annotated[int, Field(strict=True, ge=1, le=200)] = 50,
                            offset: Annotated[int, Field(strict=True, ge=0)] = 0,
                            lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'list_notebook', 'GET', '/api/v1/characters/' + str(ident) + '/notebook',
                                   params=notebook_query(q, kind, limit, offset, map), lang=lang)

    @server.tool(description="Carnet de groupe d'une campagne (joueur, MJ ou MJ IA de la campagne, characters:read) : seulement les entrées partagées avec le groupe, jamais une entrée privée. campaign = identifiant sans le préfixe campaign/. q, kind et map comme list_notebook.")
    async def read_group_notebook(campaign: CampaignSlug, ctx: Context, q: Annotated[str, Field(max_length=200)] = '',
                                  kind: Literal['note', 'npc', 'place', 'quest', 'item', 'document'] | None = None,
                                  map: MapRef = None,
                                  limit: Annotated[int, Field(strict=True, ge=1, le=200)] = 50,
                                  offset: Annotated[int, Field(strict=True, ge=0)] = 0,
                                  lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'read_group_notebook', 'GET', '/api/v1/campaigns/' + campaign + '/notebook',
                                   params=notebook_query(q, kind, limit, offset, map), lang=lang)

    @server.tool(description="Lire une entrée de carnet (entry = uuid sans le préfixe notebook-entry/) : son joueur, le groupe si elle lui est partagée, le joueur avec qui elle est partagée ; sinon not_found.")
    async def get_notebook_entry(entry: UUID, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'get_notebook_entry', 'GET', '/api/v1/notebook/' + str(entry), lang=lang)

    @server.tool(description="Écrire dans un carnet (characters:write, operation_id UUID idempotent). Joueur propriétaire : une note (kind note, npc, place, quest, item, document), visibility private (défaut), group (carnet de groupe) ou player (shared_with = character/<uuid> d'un autre joueur de la campagne). MJ humain ou MJ IA : remettre un document (kind=document, private) ; la réponse est un simple reçu. from_draft=true efface la note en cours (save_notebook_draft). pin = épingle posée sur une carte (kind=place).")
    async def add_notebook_entry(ident: UUID, operation_id: UUID, title: str, ctx: Context, content: str = '',
                                 kind: Literal['note', 'npc', 'place', 'quest', 'item', 'document'] = 'note',
                                 visibility: Literal['private', 'group', 'player'] = 'private',
                                 shared_with: str | None = None, codex_ref: str | None = None, pin: PinArg = None,
                                 from_draft: bool = False, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body = {'operation_id': str(operation_id), 'kind': kind, 'title': title, 'content': content,
                'visibility': visibility, 'from_draft': from_draft}
        if shared_with is not None: body['shared_with'] = shared_with
        if codex_ref is not None: body['codex_ref'] = codex_ref
        if pin is not None: body['pin'] = pin
        return await bridge.invoke(ctx, 'add_notebook_entry', 'POST', '/api/v1/characters/' + str(ident) + '/notebook',
                                   body=body, lang=lang)

    @server.tool(description="MJ IA (service/gm-agents, characters:state) : entrée automatique du carnet d'un personnage (kind npc, place, quest, item ; codex_ref = référence codex de l'entité). Seulement ce que le personnage sait : nom révélé, sinon sa description (« le marchand balafré »). Idempotente par codex_ref, par personnage et par campagne : un nouvel appel met l'entrée à jour.")
    async def record_notebook_entry(ident: UUID, kind: Literal['npc', 'place', 'quest', 'item'], codex_ref: str,
                                    title: str, ctx: Context, content: str = '',
                                    lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'record_notebook_entry', 'POST',
                                   '/api/v1/characters/' + str(ident) + '/notebook/automatic',
                                   body={'kind': kind, 'codex_ref': codex_ref, 'title': title, 'content': content},
                                   lang=lang)

    @server.tool(description="Joueur propriétaire : modifier une note (title, content, kind) ou la partager (visibility group, player avec shared_with = character/<uuid>, ou private). Un document du MJ ou une entrée automatique se partage sans se réécrire. expected_version obligatoire ; from_draft=true efface le brouillon de cette entrée.")
    async def update_notebook_entry(entry: UUID, expected_version: Annotated[int, Field(strict=True, ge=1)], ctx: Context,
                                    title: str | None = None, content: str | None = None,
                                    kind: Literal['note', 'npc', 'place', 'quest', 'item', 'document'] | None = None,
                                    visibility: Literal['private', 'group', 'player'] | None = None,
                                    shared_with: str | None = None, from_draft: bool = False,
                                    lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body = {key: value for key, value in (('title', title), ('content', content), ('kind', kind),
                                              ('visibility', visibility), ('shared_with', shared_with))
                if value is not None}
        return await bridge.invoke(ctx, 'update_notebook_entry', 'PATCH', '/api/v1/notebook/' + str(entry),
                                   body={'expected_version': expected_version, 'from_draft': from_draft, **body},
                                   lang=lang)

    @server.tool(description='Joueur propriétaire : supprimer une entrée de son carnet (expected_version obligatoire).')
    async def delete_notebook_entry(entry: UUID, expected_version: Annotated[int, Field(strict=True, ge=1)], ctx: Context,
                                    lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'delete_notebook_entry', 'DELETE', '/api/v1/notebook/' + str(entry),
                                   params={'expected_version': expected_version}, lang=lang)

    @server.tool(description="Joueur propriétaire : enregistrer le brouillon d'une note en cours (sans entry_id) ou d'une modification (entry_id = notebook-entry/<uuid>) ; il est effacé quand la note est enregistrée avec from_draft=true et se relit avec get_notebook_drafts.")
    async def save_notebook_draft(ident: UUID, ctx: Context, title: str = '', content: str = '',
                                  kind: Literal['note', 'npc', 'place', 'quest', 'item', 'document'] = 'note',
                                  entry_id: str | None = None, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body = {'kind': kind, 'title': title, 'content': content, **({'entry_id': entry_id} if entry_id else {})}
        return await bridge.invoke(ctx, 'save_notebook_draft', 'PUT',
                                   '/api/v1/characters/' + str(ident) + '/notebook/drafts', body=body, lang=lang)

    @server.tool(description='Joueur propriétaire : brouillons enregistrés de son carnet (note en cours, modifications en cours).')
    async def get_notebook_drafts(ident: UUID, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'get_notebook_drafts', 'GET',
                                   '/api/v1/characters/' + str(ident) + '/notebook/drafts', lang=lang)

    @server.tool(description='Jet de d20 pour ability/<carac>, save/<carac>, skill/<compétence> ou initiative (propriétaire/MJ, characters:read). mode auto : tirage serveur ; mode manual : natural = résultat du vrai dé (1..20), ou dice = les deux dés lus en avantage/désavantage (roll_mode). Le modificateur du catalogue épinglé est toujours ajouté par le serveur ; modificateur indisponible ou dé impossible = refus 422. Pas de critique sur un test. operation_id UUID idempotent (pas de relance).')
    async def roll_check(ident: UUID, check: str, mode: Literal['auto', 'manual'], operation_id: UUID, ctx: Context,
                         natural: Annotated[int, Field(strict=True, ge=1, le=20)] | None = None,
                         roll_mode: Literal['normal', 'advantage', 'disadvantage'] = 'normal',
                         dice: list[int] | None = None,
                         lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        body: dict = {'operation_id': str(operation_id), 'check': check, 'mode': mode}
        if natural is not None: body['natural'] = natural
        if roll_mode != 'normal': body['roll_mode'] = roll_mode
        if dice is not None: body['dice'] = dice
        return await bridge.invoke(ctx, 'roll_check', 'POST', '/api/v1/characters/' + str(ident) + '/rolls', body=body, lang=lang)

    @server.tool(description='Jets disponibles d’une fiche en un geste (propriétaire/MJ, characters:read) : tests, sauvegardes, compétences et initiative avec leur bonus, attaques des armes de l’inventaire (bonus d’attaque, dés de dégâts, portée) et attaque de sort par classe d’incanteur. Bonus calculés depuis le catalogue épinglé ; effet non modélisé = bonus null avec la raison dans unavailable.')
    async def list_roll_options(ident: UUID, ctx: Context, lang: Literal['en', 'fr'] = 'en') -> CallToolResult:
        return await bridge.invoke(ctx, 'list_roll_options', 'GET', '/api/v1/characters/' + str(ident) + '/roll-options', lang=lang)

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
