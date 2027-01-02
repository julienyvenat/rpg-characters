"""Session-only server pages, with all business mutations delegated to REST."""
from rpg_characters.core.sso import login_redirect
from pathlib import Path
import re
import secrets
from urllib.parse import parse_qs, quote, urlencode
from uuid import UUID, uuid4, uuid5

import httpx
from fastapi import HTTPException, Request, Query, Path as PathParam
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from starlette.concurrency import run_in_threadpool
from rpg_characters.core.rules import RulesError

from rpg_characters.core.character import ABILITIES, MODULE_ADAPTER, TEXT_ADAPTER
from rpg_characters.core.mechanics import EDITION
from rpg_kit.identity import require_scope
from rpg_characters.core.mechanics import get_mechanics, GAME_VERSION, PROGRESSION_VERSION
from rpg_characters.core.sso import csrf
from .frontend_forms import creation_form, label, submitted_choices
from .frontend_portrait import register_portrait, PORTRAIT_TEXT
from .frontend_progression import progression_form, submitted_progression
from .frontend_state import permissions, game_context, state_body, rest_body, last_short_rest
from . import frontend_sheet as sheet_view
from .frontend_join import JOIN_KEYS, join_context, query as join_query, safe_return, text_mode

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
           'previous': 'Previous', 'next': 'Next', 'print': 'Print', 'export_pdf': 'Export to PDF', 'export_pdf_light': 'Light-ink PDF', 'logout': 'Sign out', 'rules': 'Rules', 'version': 'Revision',
           'quantity': 'Quantity', 'loading': 'Loading…', 'error': 'Please check your choices and try again.',
           'unavailable': 'This action is temporarily unavailable. Please try again later.', 'conflict': 'The character changed. Reload before trying again.',
           'not_found': 'This character is unavailable.', 'forbidden': 'You cannot perform this action.',
           'standard_array': 'Standard array', 'point_buy': 'Point buy', 'wealth': 'Starting wealth selected; no starting equipment.',
           'review': 'Review all selections before confirming.', 'count': 'Choose', 'public': 'Public profile',
           'progression_limited': 'Level choices are not available for this character in this screen.', 'subclass': 'Subclass',
           'mastery': 'Weapon mastery', 'asi': 'Ability score improvement (+2)'},
    'fr': {'characters': 'Personnages', 'new': 'Créer un personnage', 'empty': 'Aucun personnage pour le moment.', 'sheet': 'Fiche de personnage',
           'inventory': 'Inventaire', 'history': 'Historique', 'progression': 'Monter de niveau', 'class': 'Classe', 'origin': 'Origine',
           'species': 'Espèce', 'background': 'Historique d’origine', 'abilities': 'Caractéristiques', 'increases': 'Augmentations d’origine',
           'languages': 'Langues', 'spells': 'Sorts', 'feats': 'Dons', 'choose': 'Actualiser les choix', 'create': 'Créer le personnage',
           'save': 'Confirmer', 'name': 'Nom', 'universe': 'Identifiant de l’univers',
           'campaign': 'Campagne · facultative', 'campaign_note': 'Un univers exige une campagne. Laissez les deux champs vides pour une fiche privée.', 'level': 'Niveau', 'hp': 'Points de vie',
           'proficiency': 'Bonus de maîtrise', 'state': 'État actuel', 'initialize': 'Suivre les ressources', 'damage': 'Dégâts',
           'heal': 'Soins', 'amount': 'Quantité', 'conditions': 'Conditions', 'equip': 'Équiper', 'unequip': 'Déséquiper',
           'previous': 'Précédent', 'next': 'Suivant', 'print': 'Imprimer', 'export_pdf': 'Exporter en PDF', 'export_pdf_light': 'PDF encre légère', 'logout': 'Déconnexion', 'rules': 'Règles', 'version': 'Révision',
           'quantity': 'Quantité', 'loading': 'Chargement…', 'error': 'Vérifiez vos choix puis réessayez.',
           'unavailable': 'Cette action est temporairement indisponible. Réessayez plus tard.', 'conflict': 'Le personnage a changé. Rechargez la fiche avant de réessayer.',
           'not_found': 'Ce personnage est indisponible.', 'forbidden': 'Vous ne pouvez pas effectuer cette action.',
           'standard_array': 'Tableau standard', 'point_buy': 'Achat de points', 'wealth': 'Richesse de départ choisie ; aucun équipement de départ.',
           'review': 'Vérifiez toutes les sélections avant de confirmer.', 'count': 'Choisissez', 'public': 'Profil public',
           'progression_limited': 'Les choix de niveau de ce personnage ne sont pas disponibles sur cet écran.', 'subclass': 'Sous-classe',
           'mastery': 'Maîtrise des armes', 'asi': 'Augmentation de caractéristique (+2)'},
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
           'Content-Security-Policy': "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; font-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'"}

TEXT['en'].update({'resources': 'Resources', 'temporary_hp': 'Temporary hit points', 'spell_slots': 'Spell slots',
    'spend': 'Spend', 'pact': 'Pact magic', 'exhaustion': 'Exhaustion', 'change': 'Change', 'add_condition': 'Add condition',
    'remove_condition': 'Remove condition', 'hit_dice': 'Hit dice', 'rest': 'Declare a rest',
    'started_at': 'Start — campaign time in seconds', 'ended_at': 'End — campaign time in seconds',
    'initial_hp': 'Hit points at the start', 'sleep_seconds': 'Sleep (seconds)', 'light_activity_seconds': 'Light activity (seconds)',
    'interruptions': 'Interruptions — one per line', 'resumed': 'Rest resumed after interruption', 'yes': 'Yes', 'no': 'No',
    'rest_note': 'The GM declares the elapsed campaign time and activities. Recovery is validated against the rules.',
    'context_required': 'Requires an action or turn validated by the table.', 'hit_die_note': 'Hit dice can be spent immediately after a completed short rest.',
    'legacy_recovery': 'Recovery and class resources are unavailable for this older character.', 'remaining': 'Remaining',
    'campaign': 'Campaign', 'unattached': 'No campaign', 'attach': 'Join a campaign', 'campaign_bound': 'The universe is provided by the campaign.',
    'resources_intro': 'Track spent resources and current conditions. Every change is recorded in the character history.'})
TEXT['fr'].update({'resources': 'Ressources', 'temporary_hp': 'Points de vie temporaires', 'spell_slots': 'Emplacements de sorts',
    'spend': 'Dépenser', 'pact': 'Magie de pacte', 'exhaustion': 'Épuisement', 'change': 'Modifier', 'add_condition': 'Ajouter un état',
    'remove_condition': 'Retirer un état', 'hit_dice': 'Dés de vie', 'rest': 'Déclarer un repos',
    'started_at': 'Début — temps de campagne en secondes', 'ended_at': 'Fin — temps de campagne en secondes',
    'initial_hp': 'Points de vie au début', 'sleep_seconds': 'Sommeil (secondes)', 'light_activity_seconds': 'Activité légère (secondes)',
    'interruptions': 'Interruptions — une par ligne', 'resumed': 'Repos repris après interruption', 'yes': 'Oui', 'no': 'Non',
    'rest_note': 'Le MJ déclare le temps écoulé et les activités dans la campagne. La récupération est validée contre les règles.',
    'context_required': 'Nécessite une action ou un tour validé par la table.', 'hit_die_note': 'Les dés de vie se dépensent juste après un repos court terminé.',
    'legacy_recovery': 'La récupération et les ressources de classe ne sont pas disponibles pour cette ancienne fiche.', 'remaining': 'Restants',
    'campaign': 'Campagne', 'unattached': 'Aucune campagne', 'attach': 'Rejoindre une campagne', 'campaign_bound': 'L’univers est fourni par la campagne.',
    'resources_intro': 'Suivez les ressources dépensées et les états actuels. Chaque changement est conservé dans l’historique de la fiche.'})

TEXT['en'].update({'text_sheet': 'Text-only sheet', 'text_sheet_note': 'No rules system: this sheet has no automatic calculation.'})
TEXT['fr'].update({'text_sheet': 'Fiche en texte seul', 'text_sheet_note': 'Sans système de règles : cette fiche n’a aucun calcul automatique.'})
# YVE-505: a sheet computed from its edition's rules module (module_sheet.html, new_module.html).
TEXT['en'].update({'m_ancestry': 'Ancestry', 'm_heritage': 'Heritage', 'm_options': 'Class options', 'm_features': 'Class features',
                   'm_feats': 'Feats', 'm_armor': 'Armor', 'm_unarmored': 'Unarmored', 'm_weapons': 'Weapons',
                   'm_attributes': 'Attribute modifiers', 'm_rank': 'Proficiency',
                   'm_note': 'Computed from the rules module of the edition. Rules text in English only.',
                   'm_unavailable': 'Not computed: a chosen option has an effect the rules module does not compute. The GM rules on it at the table.',
                   'm_licence': 'Licence'})
TEXT['fr'].update({'m_ancestry': 'Ascendance', 'm_heritage': 'Héritage', 'm_options': 'Options de classe', 'm_features': 'Aptitudes de classe',
                   'm_feats': 'Dons', 'm_armor': 'Armure', 'm_unarmored': 'Sans armure', 'm_weapons': 'Armes',
                   'm_attributes': 'Modificateurs de caractéristique', 'm_rank': 'Maîtrise',
                   'm_note': 'Calculée par le module de règles de l’édition. Texte des règles en anglais seulement.',
                   'm_unavailable': 'Non calculé : une option choisie a un effet que le module de règles ne calcule pas. Le MJ tranche à la table.',
                   'm_licence': 'Licence'})

for _lang in TEXT:
    TEXT[_lang].update(sheet_view.TEXT[_lang])


for lang, entries in PORTRAIT_TEXT.items():
    TEXT[lang].update(entries)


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

    def render(request, template, *, status=200, actor=None, form_hub=False, **values):
        lang = values.pop('lang', None) or language(request)
        join = values.pop('join', None) or {}
        # The language link never carries a return target that would be refused anyway.
        params = {key: value for key, value in request.query_params.items()
                  if key != 'return_to' or safe_return(value)} | {'lang': 'fr' if lang == 'en' else 'en'}
        character = values.get('character', {})
        can_progress = (character.get('adapter_version') in (PROGRESSION_VERSION, GAME_VERSION)
                        and (not character.get('state') or character.get('adapter_version') == GAME_VERSION))
        shown = values.pop('shown', None) or sheet_view.display(None, lang)
        # Ability names of the module also label the creation form (`t[ability]`), like the dice sentences.
        context = {'can_progress': can_progress, 'request': request, 'lang': lang, 't': TEXT[lang] | shown['names'] | shown['text'],
                   'switch_url': request.url.path + '?' + urlencode(params),
                   'csrf_token': csrf(request.cookies.get(app.state.sso.settings.cookie, '')),
                   'actor': actor, 'hub_origin': app.state.sso.settings.hub_origin,
                   'portrait_generation_enabled': settings.portrait_generation_enabled,
                   'rules_origin': settings.rules_origin, 'label': label, 'abilities': ABILITIES,
                   'operation_id': str(uuid4()), 'new_operation_id': lambda: str(uuid4()),
                   'signed': sheet_view.signed, **{key: shown[key] for key in (
                       'skill_names', 'ability_short', 'ability_names', 'modes', 'mode_labels', 'rests', 'coins')}, 'tab': None, 'proposals': None, 'progress': None,
                   'hero': sheet_view.hero(character, values.get('labels') or {}) if character else None,
                   'dice_mode': dice_mode(request), 'join': join,
                   'join_query': ('&' + join_query(join)) if join else '', **values}
        headers = HEADERS
        if form_hub or (values.get('wizard_form') or {}).get('return_to', [''])[0]:
            # PRS-10 / R-3 : l'envoi se termine (directement ou après l'étape portrait) sur la place du hub ; Chromium
            # applique form-action à la redirection qui suit l'envoi, CSP doit donc admettre le hub.
            headers = HEADERS | {'Content-Security-Policy': HEADERS['Content-Security-Policy'].replace(
                "form-action 'self'", "form-action 'self' " + app.state.sso.settings.hub_origin)}
        return templates.TemplateResponse(request=request, name=template, context=context,
                                          status_code=status, headers=headers)

    async def shown(request, character):
        """Names and labels of the character's edition, from its rules module; identifiers as they are if unreachable."""
        lang, edition = language(request), (character or {}).get('edition_id')
        module = None
        if edition and character.get('adapter_version') != TEXT_ADAPTER:
            module = await run_in_threadpool(app.state.rules.module, edition, lang, request.state.request_id)
        return sheet_view.display(module, lang)

    async def names(request, character=None):
        version = (character or {}).get('adapter_version', settings.mechanics_version)
        if version == TEXT_ADAPTER: return {}
        if version.startswith(MODULE_ADAPTER): return dict((character.get('derived') or {}).get('names') or {})
        try:
            catalog = await run_in_threadpool(get_mechanics, app.state.rules, lang=language(request),
                                             version=version, request_id=request.state.request_id)
            return catalog['data']['labels']
        except (RulesError, ValueError):
            return {}

    def dice_mode(request):
        return 'manual' if request.cookies.get(sheet_view.DICE_COOKIE) == 'manual' else 'auto'

    def remember_dice(response, mode):
        # FP-9: the chosen mode is kept on this device for the next rolls; never a secret.
        response.set_cookie(sheet_view.DICE_COOKIE, mode, max_age=365 * 86400, httponly=True,
                            secure=not settings.development, samesite='strict', path='/characters')
        return response

    async def pending(request, ident, character):
        if not character.get('owner_sub'):
            return None
        status, page = await rest(request, 'GET', '/api/v1/characters/' + str(ident) + '/proposals',
                                  params={'status': 'pending', 'limit': 20})
        if status != 200:
            return None
        items = page['items']
        if any('job_ref' in item['change'] for item in items if item['change'].get('kind') == 'portrait'):
            # Vue du propriétaire : la carte du nouveau portrait n'apparaît qu'une fois media l'a produit (lot 5).
            status, card = await rest(request, 'GET', '/api/v1/characters/' + str(ident) + '/portrait-proposal')
            ready = card['proposal'] if status == 200 else None
            items = [ready if item['change'].get('kind') == 'portrait' else item for item in items
                     if item['change'].get('kind') != 'portrait' or ready and item['id'] == ready['id']]
        return items

    async def progress(request, ident, character):
        """XP et montée en attente (XP-8) ; une campagne absente ou un service indisponible laisse « non suivie »."""
        if not character.get('campaign_ref'):
            return None
        status, body = await rest(request, 'GET', '/api/v1/characters/' + str(ident) + '/progression')
        if status != 200:
            return None
        goal = body.get('next_level_xp')
        body['xp_percent'] = min(100, 10 * (10 * body['xp'] // goal)) if goal else 100
        return body

    def back(request, ident, tab):
        paths = {'stats': '', 'inventory': '/inventory', 'spells': '/spells', 'story': '/story'}
        return RedirectResponse('/characters/' + str(ident) + paths.get(tab, '') + '?lang=' + language(request), 303, headers=HEADERS)

    def failure(request, status, actor=None):
        key = {403: 'forbidden', 404: 'not_found', 409: 'conflict', 503: 'unavailable'}.get(status, 'error')
        return render(request, 'error.html', status=status, actor=actor, error=TEXT[language(request)][key])

    def page_error(request, status, headers=None):
        # Français par défaut : l'adresse venue du hub ne précise pas la langue, et une langue invalide ne doit pas
        # produire une seconde erreur.
        lang = 'en' if request.query_params.get('lang') == 'en' else 'fr'
        key = {403: 'forbidden', 404: 'not_found', 409: 'conflict', 503: 'unavailable'}.get(status, 'error')
        response = render(request, 'error.html', status=status, lang=lang, error=TEXT[lang][key])
        response.headers.update({key: value for key, value in (headers or {}).items() if key.lower() != 'content-type'})
        return response

    app.state.page_error = page_error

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
        if actor is None: return login_redirect(request)
        status, page = await rest(request, 'GET', '/api/v1/characters', params={'limit': limit, 'offset': offset})
        if status != 200: return failure(request, status, actor)
        return render(request, 'list.html', actor=actor, page=page, labels=await names(request))

    async def campaign_choices(request, actor):
        from rpg_characters.core.access import DependencyUnavailable
        try:
            return await run_in_threadpool(app.state.characters.access.campaign_choices, actor, request.state.request_id), None
        except (DependencyUnavailable, AttributeError):
            return [], TEXT[language(request)]['unavailable']

    def join_of(values):
        return join_context(values)

    def join_form(join):
        return {key: [value] for key, value in join.items()}

    def join_target(request, character, join):
        ident = character['id'].split('/')[-1]
        if join.get('return_to'):
            # R-3: the portrait step comes first, then the hub gets the new sheet reference.
            return RedirectResponse('/characters/' + ident + '/portrait-step?' + urlencode(
                {'return_to': join['return_to'], 'lang': language(request)}), 303, headers=HEADERS)
        return RedirectResponse('/characters/' + ident + '?lang=' + language(request), 303, headers=HEADERS)

    def available(join, campaigns):
        """Ouverte depuis le hub, la campagne n'est gardée que si elle est déjà disponible ici ; sinon fiche privée,
        que le hub rattache à la place (PRS-10)."""
        if join.get('campaign_ref') and join['campaign_ref'] not in {item['ref'] for item in campaigns}:
            return {key: value for key, value in join.items() if key not in ('campaign_ref', 'universe_ref')}, True
        return join, False

    async def setup(request, actor, class_ref, species_ref, background_ref, error=None, join=None):
        status, options = await rest(request, 'GET', '/api/v1/systems/dnd5e-srd-5.2.1/creation-options')
        if status != 200: return failure(request, status, actor)
        try: defaults, fields = creation_form(options, class_ref, species_ref, background_ref)
        except (ValueError, KeyError, TypeError): return failure(request, 422, actor)
        campaigns, campaign_error = await campaign_choices(request, actor)
        join, _ = available(join or {}, campaigns)
        return render(request, 'new.html', shown=await shown(request, {'edition_id': EDITION}), actor=actor, options=options, defaults=defaults, fields=fields, error=error, campaigns=campaigns, campaign_error=campaign_error,
                      join=join, wizard_form=join_form(join or {}))

    def text_form(request, actor, join, *, form=None, error=None, status=200):
        return render(request, 'new_text.html', status=status, actor=actor, join=join, entered=form or {}, error=error)

    async def creation_facets(request, join):
        """YVE-505: the facets a rules-module sheet is built from, or None when the edition's module does not provide
        character creation (the text-only sheet of R-4 is then written)."""
        try:
            return await run_in_threadpool(app.state.rules.creation_module, join['edition_id'], language(request),
                                           request.state.request_id)
        except RulesError as error:
            if error.code == 'unsupported_mechanics':
                return None
            raise

    def module_form(request, actor, join, facets, *, form=None, picked=None, chosen=None, error=None, status=200):
        from .frontend_module import page
        view = page(facets['character_creation'], facets['abilities_skills'], chosen, picked)
        return render(request, 'new_module.html', status=status, actor=actor, join=join, entered=form or {},
                      error=error, view=view)

    async def create_module(request, actor, form):
        """YVE-505: step 1 (ancestry, heritage, background, class), then step 2 (what they leave to choose), then the sheet."""
        from .frontend_module import LISTS, PICKS, SINGLES, picks, submitted
        lang, join = language(request), join_of(form)
        action = one(form, 'action') if 'action' in form else 'next'
        if (not text_mode(join) or join['edition_id'] != one(form, 'edition_id') or action not in ('next', 'create')
                or set(form) - {'csrf_token', 'operation_id', 'name', 'description', 'action', 'module_step', *JOIN_KEYS,
                                *PICKS, *SINGLES, *LISTS} - {key for key in form if key.startswith('option.')}):
            return failure(request, 422, actor)
        facets = await creation_facets(request, join)
        if facets is None: return failure(request, 422, actor)
        creation = facets['character_creation']
        try: picked = picks(creation, form)
        except ValueError: return module_form(request, actor, join, facets, form=form, status=422, error=TEXT[lang]['error'])
        if action == 'next' or one(form, 'module_step') != '2':
            return module_form(request, actor, join, facets, form=form, picked=picked)
        choices = submitted(form, list(creation['classes'][picked['class_ref']].get('options') or {}))
        body = {'expected_version': 0, 'operation_id': one(form, 'operation_id'), 'name': one(form, 'name').strip(),
                'description': one(form, 'description') if 'description' in form else '',
                'edition_id': join['edition_id'], 'module_choices': choices}
        body.update({key: join[key] for key in ('campaign_ref', 'universe_ref') if key in join})
        status, character = await rest(request, 'POST', '/api/v1/characters', body=body, form=form)
        if status == 201: return join_target(request, character, join)
        if status not in (409, 422): return failure(request, status, actor)
        message = TEXT[lang]['conflict' if status == 409 else 'error']
        if status == 422:
            message = ('Ces choix ne sont pas permis par les règles : vérifiez les primes, le nombre de compétences et '
                       'les dons.' if lang == 'fr' else 'The rules do not allow these choices: check the boosts, the number '
                       'of skills and the feats.')
        return module_form(request, actor, join, facets, form=form, picked=picked, chosen=choices, error=message,
                           status=status)

    async def create_text(request, actor, form):
        """R-4: a universe whose edition has no supported rules gets a text-only sheet."""
        lang = language(request)
        join = join_of(form)
        if (set(form) - {'csrf_token', 'operation_id', 'name', 'description', 'text_sheet', 'action', *JOIN_KEYS}
                or not text_mode(join) or join['edition_id'] != one(form, 'edition_id')):
            return failure(request, 422, actor)
        body = {'expected_version': 0, 'operation_id': one(form, 'operation_id'), 'name': one(form, 'name').strip(),
                'description': one(form, 'description') if 'description' in form else '',
                'edition_id': join['edition_id'], 'text_sheet': one(form, 'text_sheet')}
        body.update({key: join[key] for key in ('campaign_ref', 'universe_ref') if key in join})
        status, character = await rest(request, 'POST', '/api/v1/characters', body=body, form=form)
        if status == 201: return join_target(request, character, join)
        if status not in (409, 422): return failure(request, status, actor)
        key = 'conflict' if status == 409 else 'error'
        return text_form(request, actor, join, form=form, error=TEXT[lang][key], status=status)

    @app.get('/characters/describe', include_in_schema=False)
    async def describe(request: Request):
        actor=actor_or_login(request)
        if actor is None: return login_redirect(request)
        if 'characters:write' not in actor['scope']: return failure(request,403,actor)
        join=join_of(request.query_params)
        if text_mode(join):
            # No rules catalogue to propose from: the text-only sheet is written directly.
            return RedirectResponse('/characters/new?'+join_query(join,lang=language(request)),303,headers=HEADERS)
        campaigns,campaign_error=await campaign_choices(request,actor)
        join,private=available(join,campaigns)
        return render(request,'describe.html',actor=actor,campaigns=campaigns,campaign_error=campaign_error,
                      join=join,entered=join_form(join),private_until_seat=private)

    @app.post('/characters/describe', include_in_schema=False)
    async def propose_description(request: Request):
        from rpg_characters.core.description_creation import ProposalBusy
        from .frontend_description import prepare_form
        from rpg_characters.core.access import DependencyUnavailable
        from rpg_characters.core.creation import CreationValidationError
        actor=principal(request)
        if 'characters:write' not in actor['scope']: return failure(request,403,actor)
        form=await form_data(request)
        if set(form)-{'csrf_token','operation_id','description',*JOIN_KEYS}: return failure(request,422,actor)
        join=join_of(form)
        if text_mode(join): return failure(request,422,actor)
        description=one(form,'description').strip()
        campaign=one(form,'campaign_ref').strip()
        try: operation=str(UUID(one(form,'operation_id')))
        except ValueError: return failure(request,422,actor)
        if not 10<=len(description)<=4000: return failure(request,422,actor)
        await run_in_threadpool(app.state.characters.authorize_mutation,actor,request.state.request_id)
        campaigns,campaign_error=await campaign_choices(request,actor)
        def current_author():
            current=principal(request)
            if current['sub']!=actor['sub'] or 'characters:write' not in current['scope']: raise HTTPException(403)
            return current
        async def retry(message, status=503):
            current=current_author()
            return render(request,'describe.html',status=status,actor=current,campaigns=campaigns,
                          campaign_error=campaign_error,entered=form,error=message,join=join)
        if campaign and campaign not in {item['ref'] for item in campaigns}:
            return await retry('Choisissez une campagne disponible.' if language(request)=='fr' else 'Choose an available campaign.',422)
        try:
            catalog=await run_in_threadpool(get_mechanics,app.state.rules,lang=language(request),
                version=settings.mechanics_version,request_id=request.state.request_id)
            from rpg_characters.core.creation import CreationGuide
            options=CreationGuide(catalog,language(request)).options()
            current_author()
            profile=await run_in_threadpool(app.state.description_client.propose,actor['sub'],description,
                language(request),operation,options,request.state.request_id)
            current=principal(request)
            if current['sub']!=actor['sub'] or 'characters:write' not in current['scope']: return failure(request,403,current)
            await run_in_threadpool(app.state.characters.authorize_mutation,current,request.state.request_id)
            campaigns,campaign_error=await campaign_choices(request,current)
            if campaign and campaign not in {item['ref'] for item in campaigns}:
                return await retry('La campagne n’est plus disponible. Choisissez à nouveau.' if language(request)=='fr' else 'The campaign is no longer available. Choose again.',422)
            defaults,fields,wizard=prepare_form(catalog,profile,str(uuid4()),campaign)
            wizard.update({key:[value] for key,value in join.items() if key!='campaign_ref'})
        except ProposalBusy:
            return await retry('Une proposition est déjà en cours ou vient d’être demandée. Réessayez dans trente secondes.' if language(request)=='fr' else 'A proposal is already running or was just requested. Retry in thirty seconds.',429)
        except (DependencyUnavailable,RulesError,CreationValidationError,ValueError,KeyError,TypeError):
            return await retry('La proposition est indisponible pour le moment. Votre description est conservée ; vous pouvez réessayer ou utiliser la création guidée.' if language(request)=='fr' else 'The proposal is temporarily unavailable. Your description is preserved; retry or use guided creation.')
        current=current_author()
        return render(request,'new.html',shown=await shown(request,{'edition_id':EDITION}),actor=current,options=options,defaults=defaults,fields=fields,
                      wizard_form=wizard,campaigns=campaigns,campaign_error=campaign_error,proposed_profile=profile,join=join)

    @app.get('/characters/new', include_in_schema=False)
    async def new(request: Request, class_ref: str = 'class/fighter', species_ref: str = 'species/dwarf', background_ref: str = 'background/soldier'):
        actor = actor_or_login(request)
        if actor is None: return login_redirect(request)
        if 'characters:write' not in actor['scope']: return failure(request, 403, actor)
        join = join_of(request.query_params)
        if text_mode(join):
            facets = await creation_facets(request, join)
            return module_form(request, actor, join, facets) if facets else text_form(request, actor, join)
        return await setup(request, actor, class_ref, species_ref, background_ref, join=join)

    @app.post('/characters/new', include_in_schema=False)
    async def create(request: Request):
        actor = principal(request)
        form = await form_data(request)
        if 'module_step' in form:
            return await create_module(request, actor, form)
        if 'text_sheet' in form:
            try: return await create_text(request, actor, form)
            except ValueError: return failure(request, 422, actor)
        join = join_of(form)
        try:
            if text_mode(join): raise ValueError()
            refs = tuple(one(form, key) for key in ('class_ref', 'species_ref', 'background_ref'))
            status, options = await rest(request, 'GET', '/api/v1/systems/dnd5e-srd-5.2.1/creation-options')
            if status != 200: return failure(request, status, actor)
            action = one(form, 'action') if 'action' in form else 'save'
            if action not in ('create', 'save', 'roll', 'refresh'): raise ValueError()
            if action == 'roll':
                roll_operation = str(uuid5(UUID(one(form, 'operation_id')), 'ability-rolls'))
                status, rolled = await rest(request, 'POST', '/api/v1/systems/dnd5e-srd-5.2.1/ability-rolls',
                    body={'operation_id': roll_operation, 'expected_version': 0}, form=form)
                if status != 200: return failure(request, status, actor)
                form['roll_id'] = [rolled['roll_id']]
                form['ability_method'] = ['rolled']
                for key, score in zip(ABILITIES, rolled['scores']): form['base_abilities.'+key] = [str(score)]
            defaults, fields = creation_form(options, *refs, form=form)
            if action in ('roll', 'refresh'):
                campaigns, campaign_error = await campaign_choices(request, actor)
                return render(request, 'new.html', shown=await shown(request, {'edition_id': EDITION}), actor=actor, options=options, defaults=defaults, fields=fields,
                              wizard_form=form, campaigns=campaigns, campaign_error=campaign_error, join=join,
                              rolled_scores=rolled['scores'] if action == 'roll' else [])
            choices = submitted_choices(defaults, fields, form)
            campaigns, campaign_error = await campaign_choices(request, actor)
            campaign = one(form, 'campaign_ref').strip()
            if campaign and campaign not in {item['ref'] for item in campaigns}:
                return render(request, 'new.html', shown=await shown(request, {'edition_id': EDITION}), actor=actor, options=options, defaults=defaults, fields=fields,
                              wizard_form=form, campaigns=campaigns, campaign_error=campaign_error, join=join,
                              error='Choisissez une campagne disponible ou un personnage privé.' if language(request)=='fr'
                              else 'Choose an available campaign or a private character.')
            body = {'expected_version': 0, 'operation_id': one(form, 'operation_id'),
                    'name': one(form, 'name'), 'choices': choices}
            if 'description' in form: body['description'] = one(form, 'description')
            # Universe is resolved by the existing campaign authority at REST creation.
            if campaign: body['campaign_ref'] = campaign
            if campaign:
                # Hub context (R-1): REST rechecks the campaign universe and edition.
                body.update({key: join[key] for key in ('universe_ref', 'edition_id') if key in join})
        except (ValueError, KeyError, TypeError): return failure(request, 422, actor)
        status, character = await rest(request, 'POST', '/api/v1/characters', body=body, form=form)
        if status != 201: return failure(request, status, actor)
        return join_target(request, character, join)

    @app.get('/characters/{ident}/theme.css', include_in_schema=False)
    async def theme_css(request: Request, ident: UUID):
        """Accent et police de titres de l'univers du personnage (direction artistique, lot 6) ; vide : la charte."""
        from fastapi.responses import Response
        from rpg_characters.core.theme import stylesheet
        css = ''
        if actor_or_login(request) is not None:
            try:
                status, body = await rest(request, 'GET', '/api/v1/characters/' + str(ident) + '/theme')
                css = stylesheet(body.get('theme')) if status == 200 and isinstance(body, dict) else ''
            except ValueError:  # réponse non JSON : la charte
                css = ''
        return Response(css, media_type='text/css', headers=HEADERS | {'Cache-Control': 'private, max-age=300'})

    @app.get('/characters/{ident}', include_in_schema=False)
    async def sheet(request: Request, ident: UUID, portrait_offset: int = Query(0, ge=0)):
        actor = actor_or_login(request)
        if actor is None: return login_redirect(request)
        status, character = await rest(request, 'GET', '/api/v1/characters/' + str(ident))
        if status != 200: return failure(request, status, actor)
        bonuses = {}
        if character.get('owner_sub') and character['data'].get('progression'):
            status, bonuses = await rest(request, 'GET', '/api/v1/characters/' + str(ident) + '/check-bonuses')
            if status != 200: bonuses = {}
        campaigns, campaign_error = await campaign_choices(request, actor)
        portraits, portrait_error = {'items': [], 'total': 0, 'offset': portrait_offset, 'limit': 50}, None
        if character.get('owner_sub') == actor['sub']:
            try: portraits = await run_in_threadpool(app.state.media.choices, actor['sub'], character.get('campaign_ref'), request.state.request_id, portrait_offset)
            except Exception: portrait_error = TEXT[language(request)]['unavailable']
        display = await shown(request, character)
        module = None
        if character.get('owner_sub') and str(character.get('adapter_version')).startswith(MODULE_ADAPTER):
            # YVE-505: a sheet computed from its rules module shows the module's words (attributes, skills, saves).
            module = await run_in_threadpool(app.state.rules.module, character['edition_id'], language(request),
                                             request.state.request_id)
            module = module or {'abilities': [], 'skills': [], 'saves': []}
        return render(request, 'sheet.html', actor=actor, character=character, ident=str(ident), tab='stats', shown=display,
                      module=module,
                      campaigns=campaigns, campaign_error=campaign_error, portraits=portraits, portrait_error=portrait_error,
                      **permissions(character, actor), labels=await names(request, character),
                      proposals=await pending(request, ident, character), progress=await progress(request, ident, character),
                      stats=sheet_view.stats(character, bonuses, display['skills']))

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
    async def details(request: Request, ident: UUID, limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                      q: str = Query('', max_length=100)):
        actor = actor_or_login(request)
        if actor is None: return login_redirect(request)
        kind = request.url.path.rsplit('/', 1)[-1]
        status, page = await rest(request, 'GET', '/api/v1/characters/' + str(ident) + '/' + kind,
                                   params={'limit': limit, 'offset': offset})
        if status != 200: return failure(request, status, actor)
        status, character = await rest(request, 'GET', '/api/v1/characters/' + str(ident))
        if status != 200: return failure(request, status, actor)
        labels, display = await names(request, character), await shown(request, character)
        return render(request, kind + '.html', actor=actor, page=page, character=character, ident=str(ident), shown=display,
                      **permissions(character, actor), labels=labels, tab='inventory' if kind == 'inventory' else 'story',
                      proposals=await pending(request, ident, character), progress=await progress(request, ident, character),
                      bag=sheet_view.inventory(character, labels, q, display['coins']) if kind == 'inventory' else None)

    @app.get('/campaigns/{campaign}/progression', include_in_schema=False)
    async def party_progression(request: Request, campaign: str = PathParam(pattern=r'^[a-z0-9]+(?:-[a-z0-9]+)*$', max_length=64)):
        """Progression du groupe (XP-7) ; le MJ humain y attribue, valide les propositions du MJ IA et annule."""
        actor = actor_or_login(request)
        if actor is None: return login_redirect(request)
        status, view = await rest(request, 'GET', '/api/v1/campaigns/' + campaign + '/progression')
        if status != 200: return failure(request, status, actor)
        return render(request, 'progression.html', actor=actor, view=view, campaign=campaign)

    @app.post('/campaigns/{campaign}/progression', include_in_schema=False)
    async def party_progression_action(request: Request, campaign: str = PathParam(pattern=r'^[a-z0-9]+(?:-[a-z0-9]+)*$', max_length=64)):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'operation_id', 'action', 'amount', 'reason', 'title', 'award', 'decision', 'character', 'level'}:
            return failure(request, 422, actor)
        base = '/api/v1/campaigns/' + campaign
        try:
            action, operation = one(form, 'action'), one(form, 'operation_id')
            if action == 'xp':
                path, body = base + '/xp-awards', {'operation_id': operation, 'source': 'manual',
                                                    'amount': int(one(form, 'amount')), 'reason': one(form, 'reason')}
            elif action == 'milestone':
                path, body = base + '/milestones', {'operation_id': operation, 'title': one(form, 'title'),
                                                     'reason': one(form, 'reason')}
            elif action == 'level_up_cancel':
                # XP-12 : le MJ humain annule la dernière montée ; le joueur la refait avec l'assistant.
                path = '/api/v1/characters/' + str(UUID(one(form, 'character')))
                status, character = await rest(request, 'GET', path)
                if status != 200: return failure(request, status, actor)
                # La montée visée est celle du niveau que le MJ a vu : une montée faite depuis n'est pas annulée.
                if character['derived'].get('total_level') != int(one(form, 'level')): return failure(request, 409, actor)
                path, body = path + '/level-up/cancel', {'operation_id': operation, 'reason': one(form, 'reason') or None,
                                                         'expected_version': character['version']}
            elif action in ('decision', 'cancel'):
                award = str(UUID(one(form, 'award')))
                path = base + '/awards/' + award + '/' + action
                body = {'operation_id': operation} | ({'decision': one(form, 'decision')} if action == 'decision' else {})
            else:
                raise ValueError()
        except ValueError: return failure(request, 422, actor)
        status, _ = await rest(request, 'POST', path, body=body, form=form)
        if status not in (200, 201): return failure(request, status, actor)
        return RedirectResponse('/campaigns/' + campaign + '/progression?lang=' + language(request), 303, headers=HEADERS)

    @app.get('/characters/{ident}/resources', include_in_schema=False)
    async def resources(request: Request, ident: UUID):
        actor = actor_or_login(request)
        if actor is None: return login_redirect(request)
        path = '/api/v1/characters/' + str(ident)
        status, result = await rest(request, 'GET', path + '/export')
        if status != 200: return failure(request, status, actor)
        character = result['character']
        if character['adapter_version'] == TEXT_ADAPTER: return failure(request, 409, actor)
        catalog = await run_in_threadpool(get_mechanics, app.state.rules, lang=language(request),
                      version=character['adapter_version'], request_id=request.state.request_id)
        context = game_context(character, catalog)
        short_rest = None
        if context['recovery'] and character.get('state'):
            status, history = await rest(request, 'GET', path + '/history', params={'limit': 200})
            if status != 200: return failure(request, status, actor)
            if history['total'] > 200:
                status, history = await rest(request, 'GET', path + '/history', params={'limit': 200, 'offset': history['total'] - 200})
                if status != 200: return failure(request, status, actor)
            short_rest = last_short_rest(history['items'])
        return render(request, 'resources.html', actor=actor, character=character, ident=str(ident), shown=await shown(request, character),
                      **permissions(character, actor), **context, short_rest=short_rest)

    @app.post('/characters/{ident}/rest', include_in_schema=False)
    async def declare_rest(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        try: body = rest_body(form, one)
        except ValueError: return failure(request, 422, actor)
        status, _ = await rest(request, 'POST', '/api/v1/characters/' + str(ident) + '/rest', body=body, form=form)
        if status != 200: return failure(request, status, actor)
        return RedirectResponse('/characters/' + str(ident) + '/resources?lang=' + language(request), 303, headers=HEADERS)

    @app.post('/characters/{ident}/campaign', include_in_schema=False)
    async def attach_campaign(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'operation_id', 'expected_version', 'campaign_ref'}: return failure(request, 422, actor)
        try:
            body = {'operation_id': one(form, 'operation_id'), 'expected_version': int(one(form, 'expected_version')),
                    'campaign_ref': one(form, 'campaign_ref')}
        except ValueError: return failure(request, 422, actor)
        status, _ = await rest(request, 'PATCH', '/api/v1/characters/' + str(ident) + '/campaign', body=body, form=form)
        if status != 200: return failure(request, status, actor)
        return RedirectResponse('/characters/' + str(ident) + '?lang=' + language(request), 303, headers=HEADERS)

    @app.post('/characters/{ident}/state', include_in_schema=False)
    async def state(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        try: body = state_body(form, one)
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

    async def progression_context(request, ident, actor, selections=None, expected_version=None):
        status, character = await rest(request, 'GET', '/api/v1/characters/' + str(ident) + '/export')
        if status != 200: return status, None, None, None
        character = character['character']
        if character['owner_sub'] != actor['sub'] or 'characters:write' not in actor['scope']: return 403, None, None, None
        if character['adapter_version'] == TEXT_ADAPTER: return 409, None, None, None
        if expected_version is not None:
            if expected_version < 1: return 422, None, None, None
            if expected_version > character['version']: return 409, None, None, None
            if expected_version != character['version']:
                # Translate retries against their original revision, then let REST
                # check the receipt, payload, current permissions and version.
                status, history = await rest(request, 'GET', '/api/v1/characters/' + str(ident) + '/history',
                                             params={'offset': expected_version - 1, 'limit': 1})
                if status != 200: return status, None, None, None
                rows = history['items']
                if not rows or rows[0]['version'] != expected_version: return 409, None, None, None
                character = {**character, **rows[0]['snapshot'], 'version': expected_version}
        if character['state'] and character['adapter_version'] != GAME_VERSION:
            return 200, character, None, None
        catalog = await run_in_threadpool(get_mechanics, app.state.rules, lang=language(request), version=character['adapter_version'], request_id=request.state.request_id)
        data = character['data'].get('progression', {})
        try: context = progression_form(catalog, data, selections)
        except (ValueError, KeyError, IndexError): return 422, None, None, None
        return 200, character, context, catalog['data']['labels']

    @app.get('/characters/{ident}/level-up', include_in_schema=False)
    async def level_up_page(request: Request, ident: UUID):
        actor = actor_or_login(request)
        if actor is None: return login_redirect(request)
        status, character, choices, labels = await progression_context(request, ident, actor)
        if status != 200: return failure(request, status, actor)
        return render(request, 'level.html', actor=actor, character=character, choices=choices, labels=labels or {}, ident=str(ident))

    @app.post('/characters/{ident}/level-up', include_in_schema=False)
    async def level_up(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        try:
            action = one(form, 'action') if 'action' in form else 'save'
            if action not in ('preview', 'save'): raise ValueError()
            expected_version = int(one(form, 'expected_version'))
        except ValueError: return failure(request, 422, actor)
        status, character, choices, labels = await progression_context(
            request, ident, actor, form, expected_version=expected_version if action == 'save' else None)
        if status != 200: return failure(request, status, actor)
        if choices is None: return failure(request, 422, actor)
        try:
            if action == 'preview':
                return render(request, 'level.html', actor=actor, character=character,
                              choices=choices, labels=labels or {}, ident=str(ident))
            change = submitted_progression(choices, form)
            body = {'expected_version': int(one(form, 'expected_version')), 'operation_id': one(form, 'operation_id'), 'change': change}
        except ValueError: return failure(request, 422, actor)
        status, _ = await rest(request, 'POST', '/api/v1/characters/' + str(ident) + '/level-up', body=body, form=form)
        if status != 200: return failure(request, status, actor)
        return RedirectResponse('/characters/' + str(ident) + '?lang=' + language(request), 303, headers=HEADERS)

    FIELD_NAMES = {
        'fr': {'subclass_ref': 'Sous-classe', 'weapon_mastery': 'Bottes d’arme', 'feat.ref': 'Don',
               'spells.cantrips': 'Sorts mineurs', 'spells.prepared': 'Sorts préparés', 'spells.spellbook': 'Grimoire',
               'savant_spells': 'Sorts du savant', 'metamagic': 'Métamagie', 'wild_shapes': 'Formes sauvages',
               'style_cantrips': 'Sorts mineurs du style', 'increase': 'Augmentation', 'invocation': 'Manifestation',
               'arcanum': 'Arcanum mystique'},
        'en': {'subclass_ref': 'Subclass', 'weapon_mastery': 'Weapon mastery', 'feat.ref': 'Feat',
               'spells.cantrips': 'Cantrips', 'spells.prepared': 'Prepared spells', 'spells.spellbook': 'Spellbook',
               'savant_spells': 'Savant spells', 'metamagic': 'Metamagic', 'wild_shapes': 'Wild Shape forms',
               'style_cantrips': 'Style cantrips', 'increase': 'Increase', 'invocation': 'Invocation',
               'arcanum': 'Mystic Arcanum'}}

    def field_label(name, lang, labels, shown):
        """Nom lisible d'un champ de l'assistant (`feat.increases.strength` → « Augmentation FOR »)."""
        words, parts = FIELD_NAMES[lang], name.split('.')
        if name in words: return words[name]
        if name.startswith('feat.increases.') or name.startswith('invocation_feats.'):
            return words['increase'] + ' ' + shown['ability_short'][parts[-1]]
        if parts[0] == 'invocations': return words['invocation'] + ' ' + str(int(parts[1]) + 1) + ('' if parts[-1] == 'ref' else ' · ' + label(parts[-1], labels))
        if parts[0] == 'arcanum': return words['arcanum'] + ' ' + parts[1]
        return label(parts[-1], labels)

    async def assistant_page(request, ident, actor, status=200, errors=None, suggestion=None):
        """Assistant de montée de niveau (CDC XP, lot 2) : une étape par page, choix publiés par rpg-rules."""
        code, view = await rest(request, 'GET', '/api/v1/characters/' + str(ident) + '/level-up/assistant')
        if code == 409 and view.get('error', {}).get('code') == 'no_pending_level':
            return render(request, 'level_assistant.html', actor=actor, view=None, ident=str(ident), labels={})
        if code != 200: return failure(request, code, actor)
        status_code, character = await rest(request, 'GET', '/api/v1/characters/' + str(ident))
        if status_code != 200: return failure(request, status_code, actor)
        display = await shown(request, character)
        return render(request, 'level_assistant.html', status=status, actor=actor, view=view, ident=str(ident), shown=display,
                      character=character, labels=await names(request, character), errors=errors or {},
                      suggestion=suggestion, field_label=lambda name, labels: field_label(name, language(request), labels, display))

    @app.get('/characters/{ident}/level-up/assistant', include_in_schema=False)
    async def level_up_assistant(request: Request, ident: UUID):
        actor = actor_or_login(request)
        if actor is None: return login_redirect(request)
        return await assistant_page(request, ident, actor)

    @app.post('/characters/{ident}/level-up/assistant', include_in_schema=False)
    async def level_up_assistant_post(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        base = '/api/v1/characters/' + str(ident) + '/level-up/assistant'
        action = one(form, 'action')
        if action == 'apply':
            status, body = await rest(request, 'POST', base + '/apply', body={'operation_id': one(form, 'operation_id')}, form=form)
            if status == 200:
                return RedirectResponse('/characters/' + str(ident) + '?lang=' + language(request), 303, headers=HEADERS)
        elif action == 'back':
            status, body = await rest(request, 'POST', base + '/back', body={'step': one(form, 'step')}, form=form)
        elif action == 'suggest':
            # Suggestion de l'IA (XP-11) : affichée et présélectionnée, rien n'est enregistré avant « Continuer ».
            status, body = await rest(request, 'POST', base + '/suggestion',
                                      body={'question': (one(form, 'question') or '')[:500]}, form=form)
            if status == 200:
                return await assistant_page(request, ident, actor, suggestion=body)
        elif action == 'step':
            code, view = await rest(request, 'GET', base)
            if code != 200: return failure(request, code, actor)
            values = {}
            try:
                for field in view['fields']:
                    raw = form.get(field['name'], [])
                    if field['kind'] == 'multiple': values[field['name']] = raw
                    elif field['kind'] == 'number': values[field['name']] = int(one(form, field['name']))
                    else: values[field['name']] = one(form, field['name'])
            except ValueError: return failure(request, 422, actor)
            status, body = await rest(request, 'POST', base + '/step', body={'step': view['step'], 'values': values}, form=form)
        else: return failure(request, 422, actor)
        if status == 422 and body.get('error', {}).get('code') == 'level_up_refused':
            errors = {}
            for item in body['error']['details']:
                errors.setdefault(item.get('field') or '', []).append(item['message'])
            return await assistant_page(request, ident, actor, status=422, errors=errors)
        if status != 200: return failure(request, status, actor)
        return RedirectResponse('/characters/' + str(ident) + '/level-up/assistant?lang=' + language(request), 303, headers=HEADERS)

    @app.get('/characters/{ident}/spells', include_in_schema=False)
    async def spells(request: Request, ident: UUID):
        actor = actor_or_login(request)
        if actor is None: return login_redirect(request)
        status, character = await rest(request, 'GET', '/api/v1/characters/' + str(ident))
        if status != 200: return failure(request, status, actor)
        if not character.get('owner_sub'): return failure(request, 403, actor)
        try:
            catalog = await run_in_threadpool(get_mechanics, app.state.rules, lang=language(request),
                          version=character['adapter_version'], request_id=request.state.request_id)
            labels, entities = catalog['data']['labels'], catalog['data']['mechanics']['entities']
        except (RulesError, ValueError):
            labels, entities = {}, {}
        return render(request, 'spells.html', actor=actor, character=character, ident=str(ident), tab='spells',
                      **permissions(character, actor), labels=labels, proposals=await pending(request, ident, character), progress=await progress(request, ident, character),
                      magic=sheet_view.spells(character, entities))

    @app.get('/characters/{ident}/story', include_in_schema=False)
    async def story(request: Request, ident: UUID):
        actor = actor_or_login(request)
        if actor is None: return login_redirect(request)
        status, character = await rest(request, 'GET', '/api/v1/characters/' + str(ident))
        if status != 200: return failure(request, status, actor)
        status, notes = await rest(request, 'GET', '/api/v1/characters/' + str(ident) + '/notes', params={'limit': 200})
        if status != 200: return failure(request, status, actor)
        return render(request, 'story.html', actor=actor, character=character, ident=str(ident), tab='story',
                      **permissions(character, actor), labels=await names(request, character),
                      proposals=await pending(request, ident, character), progress=await progress(request, ident, character), notes=notes['items'])

    async def roll_page(request, ident, actor, check, result=None, status=200):
        status_code, character = await rest(request, 'GET', '/api/v1/characters/' + str(ident))
        if status_code != 200: return failure(request, status_code, actor)
        status_code, bonus = await rest(request, 'GET', '/api/v1/characters/' + str(ident) + '/check-bonus', params={'check': check})
        if status_code != 200: return failure(request, status_code, actor)
        display = await shown(request, character)
        return render(request, 'roll.html', status=status, actor=actor, character=character, ident=str(ident), tab='stats',
                      **permissions(character, actor), labels=await names(request, character), check=check, shown=display,
                      check_label=sheet_view.check_label(check, TEXT[language(request)], display), bonus=bonus, result=result)

    @app.get('/characters/{ident}/roll', include_in_schema=False)
    async def roll_form(request: Request, ident: UUID, check: str = Query(pattern=r'^(initiative|(ability|save|skill)/[a-z_]{3,32})$')):
        actor = actor_or_login(request)
        if actor is None: return login_redirect(request)
        return await roll_page(request, ident, actor, check)

    @app.post('/characters/{ident}/roll', include_in_schema=False)
    async def roll(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'operation_id', 'check', 'mode', 'roll_mode', 'natural', 'natural_2'}: return failure(request, 422, actor)
        try:
            mode, roll_mode = one(form, 'mode'), one(form, 'roll_mode') if 'roll_mode' in form else 'normal'
            if mode not in ('auto', 'manual') or roll_mode not in ('normal', 'advantage', 'disadvantage'): raise ValueError()
            body = {'operation_id': one(form, 'operation_id'), 'check': one(form, 'check'), 'mode': mode, 'roll_mode': roll_mode}
            if mode == 'manual' and roll_mode == 'normal': body['natural'] = int(one(form, 'natural'))
            elif mode == 'manual': body['dice'] = [int(one(form, 'natural')), int(one(form, 'natural_2'))]
        except ValueError: return failure(request, 422, actor)
        status, result = await rest(request, 'POST', '/api/v1/characters/' + str(ident) + '/rolls', body=body, form=form)
        if status != 201: return failure(request, status, actor)
        # Rendered directly: reloading replays the same operation id and shows the same die.
        return remember_dice(await roll_page(request, ident, actor, body['check'], result), mode)

    @app.post('/characters/{ident}/dice-mode', include_in_schema=False)
    async def choose_dice(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'mode', 'check'}: return failure(request, 422, actor)
        mode = one(form, 'mode')
        if mode not in ('auto', 'manual'): return failure(request, 422, actor)
        check = one(form, 'check') if 'check' in form else ''
        target = '/characters/' + str(ident) + ('/roll?' + urlencode({'check': check, 'lang': language(request)})
                                                if check else '?lang=' + language(request))
        return remember_dice(RedirectResponse(target, 303, headers=HEADERS), mode)

    @app.post('/characters/{ident}/proposals', include_in_schema=False)
    async def propose(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'operation_id', 'kind', 'value', 'message', 'tab'}: return failure(request, 422, actor)
        try:
            body = {'operation_id': one(form, 'operation_id'), 'message': one(form, 'message'),
                    'change': sheet_view.change_body(one(form, 'kind'), one(form, 'value'))}
        except ValueError: return failure(request, 422, actor)
        status, _ = await rest(request, 'POST', '/api/v1/characters/' + str(ident) + '/proposals', body=body, form=form)
        if status != 201: return failure(request, status, actor)
        return back(request, ident, one(form, 'tab') if 'tab' in form else 'stats')

    @app.post('/characters/{ident}/portrait-proposals', include_in_schema=False)
    async def propose_portrait(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'operation_id'}: return failure(request, 422, actor)
        try:
            body = {'operation_id': one(form, 'operation_id')}
        except ValueError: return failure(request, 422, actor)
        status, _ = await rest(request, 'POST', '/api/v1/characters/' + str(ident) + '/portrait-proposals',
                               body=body, form=form)
        if status in (409, 422):
            fr = language(request) == 'fr'
            message = (('Le portrait est déjà au style actuel de l’univers : rien de nouveau à proposer.' if fr else
                        'The portrait already has the current universe style: nothing new to propose.') if status == 409
                       else ('L’univers n’a pas de fiche de style lisible : rien à proposer.' if fr else
                             'The universe has no readable style sheet: nothing to propose.'))
            return render(request, 'error.html', status=status, actor=actor, error=message)
        if status != 201: return failure(request, status, actor)
        return back(request, ident, 'stats')

    @app.post('/characters/{ident}/proposals/{proposal}', include_in_schema=False)
    async def decide(request: Request, ident: UUID, proposal: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'operation_id', 'decision', 'expected_version', 'tab'}: return failure(request, 422, actor)
        try:
            decision = one(form, 'decision')
            body = {'operation_id': one(form, 'operation_id'), 'decision': decision}
            if decision == 'accept': body['expected_version'] = int(one(form, 'expected_version'))
        except ValueError: return failure(request, 422, actor)
        status, _ = await rest(request, 'POST', '/api/v1/characters/' + str(ident) + '/proposals/' + str(proposal) + '/decision',
                               body=body, form=form)
        if status != 200: return failure(request, status, actor)
        return back(request, ident, one(form, 'tab') if 'tab' in form else 'stats')

    @app.post('/characters/{ident}/notes', include_in_schema=False)
    async def add_note(request: Request, ident: UUID):
        actor = principal(request)
        form = await form_data(request)
        if set(form) - {'csrf_token', 'operation_id', 'title', 'body', 'visibility'}: return failure(request, 422, actor)
        body = {key: one(form, key) for key in ('operation_id', 'title', 'body', 'visibility')}
        status, _ = await rest(request, 'POST', '/api/v1/characters/' + str(ident) + '/notes', body=body, form=form)
        if status != 201: return failure(request, status, actor)
        return back(request, ident, 'story')

    register_portrait(app, principal=principal, actor_or_login=actor_or_login,
                      form_data=form_data, one=one, rest=rest, render=render,
                      failure=failure, language=language, headers=HEADERS,
                      hub_origin=lambda: app.state.sso.settings.hub_origin)
