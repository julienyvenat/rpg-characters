"""Session-only server pages, with all business mutations delegated to REST."""
from pathlib import Path
import secrets
from urllib.parse import parse_qs, urlencode
from uuid import UUID, uuid4

import httpx
from fastapi import HTTPException, Request, Query
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from rpg_characters.core.rules import RulesError

from rpg_characters.core.character import ABILITIES
from rpg_characters.core.identity import require_scope
from rpg_characters.core.mechanics import get_mechanics, GAME_VERSION, PROGRESSION_VERSION
from rpg_characters.core.sso import csrf
from .frontend_forms import creation_form, label, submitted_choices

ROOT = Path(__file__).resolve().parents[1] / 'web'
TEXT = {
    'en': {'characters': 'Characters', 'new': 'Create a character', 'empty': 'No characters yet.', 'sheet': 'Character sheet',
           'inventory': 'Inventory', 'history': 'History', 'progression': 'Level up', 'class': 'Class', 'origin': 'Origin',
           'species': 'Species', 'background': 'Background', 'abilities': 'Ability scores', 'increases': 'Background increases',
           'languages': 'Languages', 'spells': 'Spells', 'feats': 'Feats', 'choose': 'Update choices', 'create': 'Create character',
           'save': 'Confirm', 'name': 'Name', 'universe': 'Universe identifier',
           'campaign': 'Campaign · optional', 'campaign_note': 'A universe requires a campaign. Leave both fields empty for a private character.', 'level': 'Level', 'hp': 'Hit points',
           'proficiency': 'Proficiency bonus', 'state': 'Current state', 'initialize': 'Begin tracking resources', 'damage': 'Damage',
           'heal': 'Healing', 'amount': 'Amount', 'conditions': 'Conditions', 'equip': 'Equip', 'unequip': 'Unequip',
           'previous': 'Previous', 'next': 'Next', 'print': 'Print', 'logout': 'Sign out', 'rules': 'Rules', 'version': 'Revision',
           'quantity': 'Quantity', 'loading': 'Loading…', 'error': 'Please check your choices and try again.',
           'unavailable': 'This action is temporarily unavailable. Please try again later.', 'conflict': 'The character changed. Reload before trying again.',
           'not_found': 'This character is unavailable.', 'forbidden': 'You cannot perform this action.',
           'standard_array': 'Standard array', 'point_buy': 'Point buy', 'wealth': 'Starting wealth selected; no starting equipment.',
           'review': 'Review all selections before confirming.', 'count': 'Choose', 'public': 'Public profile',
           'progression_limited': 'Level choices are not available for this character in this screen.', 'subclass': 'Subclass',
           'mastery': 'Weapon mastery', 'asi': 'Ability score improvement (+2)', 'strength': 'Strength', 'dexterity': 'Dexterity',
           'constitution': 'Constitution', 'intelligence': 'Intelligence', 'wisdom': 'Wisdom', 'charisma': 'Charisma'},
    'fr': {'characters': 'Personnages', 'new': 'Créer un personnage', 'empty': 'Aucun personnage pour le moment.', 'sheet': 'Fiche de personnage',
           'inventory': 'Inventaire', 'history': 'Historique', 'progression': 'Monter de niveau', 'class': 'Classe', 'origin': 'Origine',
           'species': 'Espèce', 'background': 'Historique d’origine', 'abilities': 'Caractéristiques', 'increases': 'Augmentations d’origine',
           'languages': 'Langues', 'spells': 'Sorts', 'feats': 'Dons', 'choose': 'Actualiser les choix', 'create': 'Créer le personnage',
           'save': 'Confirmer', 'name': 'Nom', 'universe': 'Identifiant de l’univers',
           'campaign': 'Campagne · facultative', 'campaign_note': 'Un univers exige une campagne. Laissez les deux champs vides pour une fiche privée.', 'level': 'Niveau', 'hp': 'Points de vie',
           'proficiency': 'Bonus de maîtrise', 'state': 'État actuel', 'initialize': 'Suivre les ressources', 'damage': 'Dégâts',
           'heal': 'Soins', 'amount': 'Quantité', 'conditions': 'Conditions', 'equip': 'Équiper', 'unequip': 'Déséquiper',
           'previous': 'Précédent', 'next': 'Suivant', 'print': 'Imprimer', 'logout': 'Déconnexion', 'rules': 'Règles', 'version': 'Révision',
           'quantity': 'Quantité', 'loading': 'Chargement…', 'error': 'Vérifiez vos choix puis réessayez.',
           'unavailable': 'Cette action est temporairement indisponible. Réessayez plus tard.', 'conflict': 'Le personnage a changé. Rechargez la fiche avant de réessayer.',
           'not_found': 'Ce personnage est indisponible.', 'forbidden': 'Vous ne pouvez pas effectuer cette action.',
           'standard_array': 'Tableau standard', 'point_buy': 'Achat de points', 'wealth': 'Richesse de départ choisie ; aucun équipement de départ.',
           'review': 'Vérifiez toutes les sélections avant de confirmer.', 'count': 'Choisissez', 'public': 'Profil public',
           'progression_limited': 'Les choix de niveau de ce personnage ne sont pas disponibles sur cet écran.', 'subclass': 'Sous-classe',
           'mastery': 'Maîtrise des armes', 'asi': 'Augmentation de caractéristique (+2)', 'strength': 'Force', 'dexterity': 'Dextérité',
           'constitution': 'Constitution', 'intelligence': 'Intelligence', 'wisdom': 'Sagesse', 'charisma': 'Charisme'},
}
TEXT['en'].update({'ability_method': 'Ability generation', 'class_skills': 'Class skills', 'size': 'Size',
                   'profile_edit': 'Edit profile', 'description': 'Private description', 'description_public': 'Public description',
                   'small': 'Small', 'medium': 'Medium', 'prepared': 'Prepared spells', 'cantrips': 'Cantrips',
                   'spellbook': 'Spellbook', 'proficiencies': 'Proficiencies', 'skill': 'Skill', 'tool': 'Tool',
                   'tools': 'Tools', 'expertise': 'Expertise', 'fighting_style': 'Fighting style',
                   'weapon_mastery': 'Weapon mastery', 'spellcasting_ability': 'Spellcasting ability',
                   'divine_order': 'Divine order', 'primal_order': 'Primal order', 'ancestry': 'Ancestry',
                   'legacy': 'Legacy', 'keen_senses': 'Keen senses', 'language': 'Language'})
TEXT['fr'].update({'ability_method': 'Détermination des caractéristiques', 'class_skills': 'Compétences de classe', 'size': 'Taille',
                   'profile_edit': 'Modifier le profil', 'description': 'Description privée', 'description_public': 'Description publique',
                   'small': 'Petite', 'medium': 'Moyenne', 'prepared': 'Sorts préparés', 'cantrips': 'Sorts mineurs',
                   'spellbook': 'Grimoire', 'proficiencies': 'Maîtrises', 'skill': 'Compétence', 'tool': 'Outil',
                   'tools': 'Outils', 'expertise': 'Expertise', 'fighting_style': 'Style de combat',
                   'weapon_mastery': 'Maîtrise des armes', 'spellcasting_ability': 'Caractéristique d’incantation',
                   'divine_order': 'Ordre divin', 'primal_order': 'Ordre primordial', 'ancestry': 'Ascendance',
                   'legacy': 'Héritage', 'keen_senses': 'Sens aiguisés', 'language': 'Langue',
                   'common': 'Commun', 'common_sign_language': 'Langue des signes commune', 'elvish': 'Elfique',
                   'dwarvish': 'Nain', 'gnomish': 'Gnome', 'giant': 'Géant', 'goblin': 'Gobelin', 'halfling': 'Halfelin',
                   'orc': 'Orc', 'draconic': 'Draconique', 'abyssal': 'Abyssal', 'celestial': 'Céleste',
                   'infernal': 'Infernal', 'primordial': 'Primordial', 'sylvan': 'Sylvestre'})
HEADERS = {'Cache-Control': 'no-store', 'Referrer-Policy': 'same-origin', 'X-Content-Type-Options': 'nosniff',
           'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"}


def register_frontend(app, settings):
    templates = Jinja2Templates(directory=ROOT / 'templates')
    app.mount('/characters-static', StaticFiles(directory=ROOT / 'static'), name='characters-static')

    def language(request):
        value = request.query_params.get('lang', 'en')
        if value not in TEXT: raise HTTPException(422)
        return value

    def principal(request):
        value = app.state.sso.principal(request.cookies.get(app.state.sso.settings.cookie))
        try: require_scope(value, 'characters:read')
        except PermissionError: raise HTTPException(403) from None
        return value

    def render(request, template, *, status=200, actor=None, **values):
        lang = language(request)
        params = dict(request.query_params) | {'lang': 'fr' if lang == 'en' else 'en'}
        character = values.get('character', {})
        can_progress = (character.get('adapter_version') in (PROGRESSION_VERSION, GAME_VERSION)
                        and (not character.get('state') or character.get('adapter_version') == GAME_VERSION))
        context = {'can_progress': can_progress, 'request': request, 'lang': lang, 't': TEXT[lang],
                   'switch_url': request.url.path + '?' + urlencode(params),
                   'csrf_token': csrf(request.cookies.get(app.state.sso.settings.cookie, '')),
                   'actor': actor, 'hub_origin': app.state.sso.settings.hub_origin,
                   'rules_origin': settings.rules_origin, 'label': label, 'abilities': ABILITIES,
                   'operation_id': str(uuid4()), **values}
        return templates.TemplateResponse(request=request, name=template, context=context,
                                          status_code=status, headers=HEADERS)

    async def names(request, character=None):
        version = (character or {}).get('adapter_version', PROGRESSION_VERSION)
        try:
            catalog = await run_in_threadpool(get_mechanics, app.state.rules, lang=language(request),
                                             version=version, request_id=request.state.request_id)
            return catalog['data']['labels']
        except (RulesError, ValueError):
            return {}

    def failure(request, status, actor=None):
        key = {403: 'forbidden', 404: 'not_found', 409: 'conflict', 503: 'unavailable'}.get(status, 'error')
        return render(request, 'error.html', status=status, actor=actor, error=TEXT[language(request)][key])

    async def rest(request, method, path, *, body=None, params=None, form=None):
        cookie = request.cookies.get(app.state.sso.settings.cookie, '')
        headers = {'X-Request-ID': request.state.request_id}
        if method != 'GET':
            headers.update({'Origin': request.headers.get('Origin', ''), 'X-CSRF-Token': one(form, 'csrf_token')})
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                     base_url=app.state.sso.settings.ui_origin,
                                     cookies={app.state.sso.settings.cookie: cookie}, trust_env=False) as client:
            response = await client.request(method, path, headers=headers, json=body,
                          params={**(params or {}), 'lang': language(request)})
        return response.status_code, response.json()

    def actor_or_login(request):
        try: return principal(request)
        except HTTPException as exc:
            if exc.status_code == 401: return None
            raise

    async def form_data(request):
        if request.headers.get('Content-Type', '').split(';')[0] != 'application/x-www-form-urlencoded':
            raise HTTPException(422)
        try:
            values = parse_qs((await request.body()).decode(), keep_blank_values=True,
                              strict_parsing=True, max_num_fields=1500)
        except (ValueError, UnicodeError): raise HTTPException(422) from None
        cookie = request.cookies.get(app.state.sso.settings.cookie, '')
        csrf_values = values.get('csrf_token', [])
        if len(csrf_values) != 1: raise HTTPException(403)
        if (request.headers.get('Origin') != app.state.sso.settings.ui_origin or not cookie
                or not secrets.compare_digest(csrf(cookie), csrf_values[0])):
            raise HTTPException(403)
        return values

    def one(form, key):
        values = (form or {}).get(key, [])
        if len(values) != 1: raise HTTPException(422)
        return values[0]

    @app.get('/characters', include_in_schema=False)
    async def characters(request: Request, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
        actor = actor_or_login(request)
        if actor is None: return RedirectResponse('/', 303, headers=HEADERS)
        status, page = await rest(request, 'GET', '/api/v1/characters', params={'limit': limit, 'offset': offset})
        if status != 200: return failure(request, status, actor)
        return render(request, 'list.html', actor=actor, page=page, labels=await names(request))

    async def setup(request, actor, class_ref, species_ref, background_ref, error=None):
        status, options = await rest(request, 'GET', '/api/v1/systems/dnd5e-srd-5.2.1/creation-options')
        if status != 200: return failure(request, status, actor)
        try: defaults, fields = creation_form(options, class_ref, species_ref, background_ref)
        except (ValueError, KeyError, TypeError): return failure(request, 422, actor)
        return render(request, 'new.html', actor=actor, options=options, defaults=defaults, fields=fields, error=error)

    @app.get('/characters/new', include_in_schema=False)
    async def new(request: Request, class_ref: str = 'class/fighter', species_ref: str = 'species/dwarf', background_ref: str = 'background/soldier'):
        actor = actor_or_login(request)
        if actor is None: return RedirectResponse('/', 303, headers=HEADERS)
        if 'characters:write' not in actor['scope']: return failure(request, 403, actor)
        return await setup(request, actor, class_ref, species_ref, background_ref)

    @app.post('/characters/new', include_in_schema=False)
    async def create(request: Request):
        actor = principal(request)
        form = await form_data(request)
        try:
            refs = tuple(one(form, key) for key in ('class_ref', 'species_ref', 'background_ref'))
            status, options = await rest(request, 'GET', '/api/v1/systems/dnd5e-srd-5.2.1/creation-options')
            if status != 200: return failure(request, status, actor)
            defaults, fields = creation_form(options, *refs)
            choices = submitted_choices(defaults, fields, form)
            body = {'expected_version': 0, 'operation_id': one(form, 'operation_id'),
                    'name': one(form, 'name'), 'choices': choices}
            universe = one(form, 'universe').strip()
            campaign = one(form, 'campaign_ref').strip()
            if universe: body['universe_ref'] = 'codex:universe/' + universe
            if campaign: body['campaign_ref'] = campaign
        except (ValueError, KeyError, TypeError): return failure(request, 422, actor)
        status, character = await rest(request, 'POST', '/api/v1/characters', body=body, form=form)
        if status != 201: return failure(request, status, actor)
        return RedirectResponse('/characters/' + character['id'].split('/')[-1] + '?lang=' + language(request), 303, headers=HEADERS)

    @app.get('/characters/{ident}', include_in_schema=False)
    async def sheet(request: Request, ident: UUID):
        actor = actor_or_login(request)
        if actor is None: return RedirectResponse('/', 303, headers=HEADERS)
        status, character = await rest(request, 'GET', '/api/v1/characters/' + str(ident))
        if status != 200: return failure(request, status, actor)
        owner = character.get('owner_sub') == actor['sub'] and character.get('campaign_ref') is None
        profile_owner = character.get('owner_sub') == actor['sub'] and 'characters:write' in actor['scope']
        return render(request, 'sheet.html', actor=actor, character=character, ident=str(ident), owner=owner,
                      profile_owner=profile_owner, labels=await names(request, character))

    @app.post('/characters/{ident}/profile', include_in_schema=False)
    async def profile(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'operation_id', 'expected_version', 'name', 'description', 'description_public'}:
            return failure(request, 422, actor)
        try:
            body = {'operation_id': one(form, 'operation_id'), 'expected_version': int(one(form, 'expected_version')),
                    'name': one(form, 'name'), 'description': one(form, 'description'),
                    'description_public': one(form, 'description_public')}
        except ValueError:
            return failure(request, 422, actor)
        status, _ = await rest(request, 'PATCH', '/api/v1/characters/' + str(ident), body=body, form=form)
        if status != 200: return failure(request, status, actor)
        return RedirectResponse('/characters/' + str(ident) + '?lang=' + language(request), 303, headers=HEADERS)

    @app.get('/characters/{ident}/inventory', include_in_schema=False)
    @app.get('/characters/{ident}/history', include_in_schema=False)
    async def details(request: Request, ident: UUID, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0)):
        actor = actor_or_login(request)
        if actor is None: return RedirectResponse('/', 303, headers=HEADERS)
        kind = request.url.path.rsplit('/', 1)[-1]
        status, page = await rest(request, 'GET', '/api/v1/characters/' + str(ident) + '/' + kind,
                                   params={'limit': limit, 'offset': offset})
        if status != 200: return failure(request, status, actor)
        status, character = await rest(request, 'GET', '/api/v1/characters/' + str(ident))
        if status != 200: return failure(request, status, actor)
        owner = character.get('owner_sub') == actor['sub'] and character.get('campaign_ref') is None
        return render(request, kind + '.html', actor=actor, page=page, character=character, ident=str(ident), owner=owner, labels=await names(request, character))

    @app.post('/characters/{ident}/state', include_in_schema=False)
    async def state(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        allowed = {'csrf_token', 'operation_id', 'expected_version', 'kind', 'amount'}
        if set(form) - allowed: return failure(request, 422, actor)
        try:
            kind = one(form, 'kind')
            if kind not in ('initialize', 'damage', 'heal'): raise ValueError()
            body = {'kind': kind, 'operation_id': one(form, 'operation_id'), 'expected_version': int(one(form, 'expected_version'))}
            if kind != 'initialize': body['amount'] = int(one(form, 'amount'))
        except ValueError: return failure(request, 422, actor)
        status, _ = await rest(request, 'POST', '/api/v1/characters/' + str(ident) + '/state', body=body, form=form)
        if status != 200: return failure(request, status, actor)
        return RedirectResponse('/characters/' + str(ident) + '?lang=' + language(request), 303, headers=HEADERS)

    @app.post('/characters/{ident}/equip', include_in_schema=False)
    async def equip(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'operation_id', 'expected_version', 'ref', 'equipped'}: return failure(request, 422, actor)
        try:
            flag = one(form, 'equipped')
            if flag not in ('true', 'false'): raise ValueError()
            body = {'kind': 'equip', 'operation_id': one(form, 'operation_id'), 'expected_version': int(one(form, 'expected_version')),
                    'ref': one(form, 'ref'), 'equipped': flag == 'true'}
        except ValueError: return failure(request, 422, actor)
        status, _ = await rest(request, 'POST', '/api/v1/characters/' + str(ident) + '/inventory/operations', body=body, form=form)
        if status != 200: return failure(request, status, actor)
        return RedirectResponse('/characters/' + str(ident) + '/inventory?lang=' + language(request), 303, headers=HEADERS)

    async def progression_context(request, ident, actor):
        status, character = await rest(request, 'GET', '/api/v1/characters/' + str(ident) + '/export')
        if status != 200: return status, None, None, None
        character = character['character']
        if character['owner_sub'] != actor['sub'] or character['campaign_ref'] is not None: return 403, None, None, None
        if character['state'] and character['adapter_version'] != GAME_VERSION:
            return 200, character, None, None
        catalog = await run_in_threadpool(get_mechanics, app.state.rules, lang=language(request), version=character['adapter_version'], request_id=request.state.request_id)
        data = character['data'].get('progression', {})
        levels = data.get('class_levels', [])
        if not levels or set(levels) != {'class/fighter'} or len(levels) >= 20: return 200, character, None, None
        level = len(levels) + 1
        cls = catalog['data']['mechanics']['rules']['progression_choices']['classes']['class/fighter']
        mastery = cls.get('weapon_mastery', {})
        context = {'level': level, 'mastery': mastery.get('options', []), 'mastery_count': mastery.get('counts_by_class_level', {}).get(str(level), 0),
                   'subclasses': cls.get('subclass', {}).get('options', []) if level == 3 else [],
                   'asi': [key for key, score in data['abilities'].items() if score <= 18] if str(level) in cls['feat_grants_by_class_level'] else []}
        return 200, character, context, catalog['data']['labels']

    @app.get('/characters/{ident}/level-up', include_in_schema=False)
    async def level_up_page(request: Request, ident: UUID):
        actor = actor_or_login(request)
        if actor is None: return RedirectResponse('/', 303, headers=HEADERS)
        status, character, choices, labels = await progression_context(request, ident, actor)
        if status != 200: return failure(request, status, actor)
        return render(request, 'level.html', actor=actor, character=character, choices=choices, labels=labels or {}, ident=str(ident))

    @app.post('/characters/{ident}/level-up', include_in_schema=False)
    async def level_up(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'operation_id', 'expected_version', 'weapon_mastery', 'subclass_ref', 'ability'}: return failure(request, 422, actor)
        status, character, choices, labels = await progression_context(request, ident, actor)
        if status != 200: return failure(request, status, actor)
        if choices is None: return failure(request, 422, actor)
        try:
            change = {'class_ref': 'class/fighter', 'choices': {}, 'weapon_mastery': form.get('weapon_mastery', [])}
            if choices['subclasses']: change['subclass_ref'] = one(form, 'subclass_ref')
            if choices['asi']:
                ability = one(form, 'ability')
                if ability not in choices['asi']: raise ValueError()
                change['feat'] = {'ref': 'feat/ability-score-improvement', 'choices': {}, 'spells': {}, 'increases': {ability: 2}}
            body = {'expected_version': int(one(form, 'expected_version')), 'operation_id': one(form, 'operation_id'), 'change': change}
        except ValueError: return failure(request, 422, actor)
        status, _ = await rest(request, 'POST', '/api/v1/characters/' + str(ident) + '/level-up', body=body, form=form)
        if status != 200: return failure(request, status, actor)
        return RedirectResponse('/characters/' + str(ident) + '?lang=' + language(request), 303, headers=HEADERS)
