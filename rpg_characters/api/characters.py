"""REST facade over the same validated history/state core; no client overrides."""
import secrets
from threading import Lock
from typing import Literal
from uuid import UUID

from fastapi import Depends, HTTPException, Query, Request
from fastapi.responses import Response
from pydantic import Field
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, SQLModel, create_engine, select

from rpg_characters.core.access import AccessGateway, DependencyUnavailable, service_tokens
from rpg_characters.core.auth import authenticated_principal, read_principal
from rpg_characters.core.character import MODULE_ADAPTER, TEXT_ADAPTER
from rpg_characters.core.creation import CompleteCreationChoices, CreationGuide
from rpg_characters.core.history import Mutation, Revision, Rollback, VersionConflict
from rpg_characters.core.mechanics import EDITION, get_mechanics, PinnedMechanics
from rpg_characters.core.media import PortraitMedia
from rpg_characters.core.media_jobs import CharacterPortraitMedia
from rpg_characters.core.game_state import AbilityOperation, ItemGrantOperation
from . import pdf_export
from .portrait_jobs import register_portrait_jobs
from rpg_characters.core.progression_history import LevelUp
from rpg_characters.core.pdf.document import theme
from rpg_characters.core.pdf.sheet import render_sheet
from rpg_characters.core.pdf.style import universe_style
from rpg_characters.core.pregens import choices as pregen_choices, known as pregen_known
from rpg_characters.core.repository import CharacterRepository, CreateCharacter, CreatePregen, UpdateChoices, NewMutation, UpdateMetadata, UpdatePortrait, PortraitReceipt, SetCharacterCampaign, CampaignReceipt, DetachCharacterCampaign, DetachReceipt, ArchiveReceipt, RestoreCharacter, RestoreReceipt, CreationReceipt, RestDeclaration, ApproveAbilityRemoval, TransferItem, ContinueCharacter, ContinuationReceipt
from rpg_characters.core.sso import csrf
from rpg_characters.core.table_flow import CreateNote, CreateProposal, DecideProposal, RollRequest


class RulesEffects(Mutation):
    """Bricks emitted by rpg-rules for the sheet; `confirmed` records the player's confirmation (RM-16)."""
    effects: list[dict] = Field(min_length=1, max_length=10)
    confirmed: bool = False


def rules_operations(value):
    """Map engine bricks onto existing sheet operations; anything else is refused, never guessed."""
    operations = []
    for effect in value.effects:
        brick = effect.get('brick')
        if brick == 'resource.spend' and effect.get('resource') in ('spell_slot', 'pact_slot'):
            level = effect.get('slot_level')
            if type(level) is not int or not 1 <= level <= 9:
                raise HTTPException(422)
            operations.append({'kind': 'spend_slot', 'pool': 'spellcasting' if effect['resource'] == 'spell_slot' else 'pact',
                               'level': level})
        elif brick == 'item.consume':
            item, quantity, spell = effect.get('item'), effect.get('quantity', 1), effect.get('spell')
            if (not value.confirmed or not isinstance(item, str) or '#' in item or type(quantity) is not int
                    or quantity < 1 or not isinstance(spell, str)):
                raise HTTPException(422)
            operations.append({'kind': 'consume_item', 'ref': item, 'quantity': quantity, 'spell': spell,
                               'confirmed_by': 'player'})
        elif brick in ('outcome.damage', 'outcome.healing'):
            # Hit points live on the sheet: the resolved total is applied as is (temporary HP first, cap at maximum).
            total = effect.get('total')
            if type(total) is not int or not 0 <= total <= 1000000:
                raise HTTPException(422)
            if total:
                operations.append({'kind': 'damage' if brick == 'outcome.damage' else 'heal', 'amount': total})
        else:
            raise HTTPException(422)
    return operations


def register_characters(app, settings, rules, *, access=None, media_transport=None, hub_transport=None,
                        experience_rules=None, inventory_rules=None):
    # One token issuer (CHARACTERS_HUB_SECRET_FILE) shared by hub, codex and media callers: a single cache per audience.
    tokens = service_tokens(settings, hub_transport)
    access = access or AccessGateway(settings, tokens=tokens)
    media = PortraitMedia(settings, transport=media_transport, tokens=tokens)
    portrait_media = CharacterPortraitMedia(settings, transport=media_transport, tokens=tokens)
    # Establish the catalog cache schema before concurrent requests reach lazy reads.
    SQLModel.metadata.create_all(rules.engine, tables=[PinnedMechanics.__table__])
    engine = create_engine('sqlite:///' + str(settings.data_dir / 'characters.sqlite'),
                           connect_args={'check_same_thread': False})
    repository = CharacterRepository(engine, access, combat_catalog=lambda character: get_mechanics(
        rules, character.edition_id, 'en', version=character.adapter_version),
        portrait_visibility=portrait_media.revealed,
        portrait_visibility_batch=portrait_media.revealed_batch)
    app.state.characters = repository
    app.state.media = media
    from rpg_characters.core.description_creation import DescriptionClient
    app.state.description_client = DescriptionClient(settings, tokens)

    catalog_lock = Lock()

    def snapshot(request, lang, version=None):
        version = version or settings.mechanics_version
        if version == TEXT_ADAPTER:
            # Reached only after the endpoint authorized the caller on this sheet.
            raise VersionConflict('Text-only sheet', 'text_only_sheet')
        if version.startswith(MODULE_ADAPTER):
            raise VersionConflict('Rules-module sheet', 'module_sheet')
        with catalog_lock:
            return get_mechanics(rules, EDITION, lang, version=version,
                                 request_id=request.state.request_id)

    def sheet_snapshot(request, lang, version):
        """Profile, portrait, campaign and archive also apply to a text-only or rules-module sheet, without catalogue."""
        return None if version == TEXT_ADAPTER or version.startswith(MODULE_ADAPTER) else snapshot(request, lang, version)

    def mutation(request: Request, principal=Depends(authenticated_principal)):
        if not request.headers.get('Authorization'):
            sso = request.app.state.sso
            cookie = request.cookies.get(sso.settings.cookie, '')
            if (request.headers.get('Origin') != sso.settings.ui_origin or not cookie
                    or not secrets.compare_digest(csrf(cookie), request.headers.get('X-CSRF-Token', ''))):
                raise HTTPException(403)
        return principal

    register_portrait_jobs(app, settings, repository, mutation=mutation, media_transport=media_transport,
                           tokens=tokens)
    from rpg_characters.api.experience import register_experience
    register_experience(app, settings, repository, access, experience_rules, mutation=mutation)
    from rpg_characters.api.level_up import register_level_up
    from rpg_characters.core.level_up_suggestion import SuggestionClient
    register_level_up(app, repository, mutation=mutation, snapshot=snapshot,
                      suggestions=SuggestionClient(settings, tokens))

    def authorize(request, principal, ident=None, scope='characters:write'):
        return repository.authorize_mutation(principal, request.state.request_id,
                    character_id='character/' + str(ident) if ident else None, scope=scope)

    @app.get('/api/v1/systems')
    def systems(request: Request, lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        catalog = snapshot(request, lang)
        return {'items': [{'edition_id': EDITION, 'version': settings.mechanics_version,
                           'capabilities': catalog['data']['capabilities'],
                           'license': catalog['license'], 'attribution': catalog['attribution']}],
                'total': 1, 'limit': 50, 'offset': 0}

    @app.get('/api/v1/systems/{edition}/schema')
    def schema(request: Request, edition: str, lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        if edition != EDITION:
            raise LookupError('Not found')
        catalog = snapshot(request, lang)
        return {'edition_id': EDITION, 'version': settings.mechanics_version,
                'schema': {'$schema': 'https://json-schema.org/draft/2020-12/schema',
                           **CompleteCreationChoices.model_json_schema()},
                'license': catalog['license'], 'attribution': catalog['attribution']}

    @app.get('/api/v1/systems/{edition}/creation-options')
    def options(request: Request, edition: str, lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        if edition != EDITION:
            raise LookupError('Not found')
        return CreationGuide(snapshot(request, lang), lang).options()

    @app.post('/api/v1/systems/{edition}/ability-rolls')
    def rolls(request: Request, edition: str, value: NewMutation, lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        if edition != EDITION:
            raise LookupError('Not found')
        authorize(request, principal)
        catalog = snapshot(request, lang)
        try:
            return repository.generate_rolls_http(principal, value, catalog)
        except IntegrityError:
            authorize(request, principal)
            return repository.generate_rolls_http(principal, value, catalog)

    @app.post('/api/v1/characters', status_code=201)
    def create(request: Request, value: CreateCharacter, lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        # authorize_creation starts with the account check of authorize(); create_http checks again before writing.
        universe = repository.authorize_creation(principal, value, request.state.request_id)
        value = value.model_copy(update={'universe_ref': universe})
        catalog = (rules.creation_module(value.edition_id, lang, request.state.request_id) if value.module_choices is not None
                   else snapshot(request, lang) if value.text_sheet is None else None)
        try:
            return repository.create_http(principal, value, catalog)
        except IntegrityError:
            # A concurrent identical creation may have committed its unique receipt: create_http replays it.
            return repository.create_http(principal, value, catalog)

    @app.post('/api/v1/characters/pregen', status_code=201)
    def create_pregen(request: Request, value: CreatePregen, lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        """Personnage prêt (démo de recette) : fiche niveau 1 complète depuis un profil classe / espèce / historique ; pour
        une édition dont le module de règles fournit la création, classe / ascendance / historique (YVE-505)."""
        authorize(request, principal)
        if value.edition_id != EDITION:
            from rpg_characters.core.module_sheet import default_choices
            facets = rules.creation_module(value.edition_id, lang, request.state.request_id)
            try:
                built = default_choices(facets['character_creation'], facets['abilities_skills'], **value.build.model_dump())
            except (ValueError, KeyError, StopIteration):
                raise HTTPException(422) from None
            return create(request, CreateCharacter.model_validate(
                {**value.model_dump(exclude={'build'}), 'module_choices': built}), lang, principal)
        catalog, build = snapshot(request, lang), value.build.model_dump()
        if not pregen_known(catalog, **build):
            raise HTTPException(422)
        built = pregen_choices(catalog, **build)
        return create(request, CreateCharacter.model_validate({**value.model_dump(exclude={'build'}), 'choices': built}),
                      lang, principal)

    @app.get('/api/v1/characters')
    def characters(request: Request, lang: Literal['en', 'fr'] = 'en',
                   limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                   universe_ref: str | None = Query(None, pattern=r'^codex:universe/[a-z0-9]+(?:[_-][a-z0-9]+)*$', max_length=128),
                   campaign_ref: str | None = Query(None, pattern=r'^campaign/[a-z0-9]+(?:[_-][a-z0-9]+)*$', max_length=128),
                   archived: Literal['exclude', 'only'] = 'exclude',
                   principal=Depends(read_principal)):
        if archived == 'only':
            return repository.archived_page(principal, request.state.request_id, limit=limit, offset=offset,
                                            universe_ref=universe_ref, campaign_ref=campaign_ref)
        return repository.page(principal, request.state.request_id, limit=limit, offset=offset,
                               universe_ref=universe_ref, campaign_ref=campaign_ref)

    @app.get('/api/v1/characters/{ident}')
    def character(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        return repository.visible(principal, 'character/' + str(ident), request.state.request_id)

    @app.get('/api/v1/characters/{ident}/theme')
    def character_theme(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        """Thème de l'univers du personnage (CDC Direction artistique par univers, lot 6) : accent et police des titres lus
        au codex, mêmes droits que la fiche ; `null` : la charte (sans univers, sans fiche ou codex injoignable)."""
        character = repository.visible(principal, 'character/' + str(ident), request.state.request_id)
        return {'theme': access.theme(character.get('universe_ref'), character.get('campaign_ref'), request.state.request_id)}

    @app.get('/api/v1/characters/{ident}/authority')
    def authority(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        return repository.authority(principal, 'character/' + str(ident), request.state.request_id)

    @app.get('/api/v1/characters/{ident}/check-bonus')
    def check_bonus(request: Request, ident: UUID, check: str = Query(pattern=r'^(initiative|(ability|save|skill)/[a-z_]{3,32})$'),
                    lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        return repository.check_bonus(principal, 'character/' + str(ident), check, request.state.request_id)

    @app.get('/api/v1/characters/{ident}/check-bonuses')
    def check_bonuses(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        return repository.check_bonuses(principal, 'character/' + str(ident), request.state.request_id)

    @app.get('/api/v1/characters/{ident}/roll-options')
    def roll_options(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        return repository.roll_options(principal, 'character/' + str(ident), request.state.request_id,
                                       catalog=lambda character: get_mechanics(rules, character.edition_id, lang,
                                                                               version=character.adapter_version),
                                       module=lambda character: rules.module(character.edition_id, lang, request.state.request_id))

    @app.patch('/api/v1/characters/{ident}')
    def metadata(request: Request, ident: UUID, value: UpdateMetadata, lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        version = authorize(request, principal, ident)
        return repository.update_metadata(principal, 'character/' + str(ident), value, sheet_snapshot(request, lang, version))

    @app.patch('/api/v1/characters/{ident}/portrait')
    def portrait(request: Request, ident: UUID, value: UpdatePortrait,
                 lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        character_id = 'character/' + str(ident)
        context = repository.portrait_context(principal, character_id, value)
        media.verify(value.asset_ref, context[0], context[1], request.state.request_id)
        return repository.update_portrait(principal, character_id, value,
                                          sheet_snapshot(request, lang, context[2]), context)

    @app.patch('/api/v1/characters/{ident}/campaign')
    def campaign(request: Request, ident: UUID, value: SetCharacterCampaign,
                 lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        character_id = 'character/' + str(ident)
        current = repository.authorize_campaign(principal, character_id, request.state.request_id)
        if current['campaign_ref'] not in (None, value.campaign_ref):
            raise VersionConflict('Character already attached')
        universe = access.campaign(principal, value.campaign_ref, current['edition_id'],
                                  request.state.request_id, universe_ref=current['universe_ref'])
        catalog = sheet_snapshot(request, lang, current['adapter_version'])
        try:
            return repository.set_campaign(principal, character_id, value, catalog, universe)
        except (IntegrityError, VersionConflict):
            repository.authorize_campaign(principal, character_id, request.state.request_id)
            access.campaign(principal, value.campaign_ref, current['edition_id'],
                            request.state.request_id, universe_ref=universe)
            return repository.set_campaign(principal, character_id, value, catalog, universe)

    @app.post('/api/v1/characters/{ident}/campaign/detach')
    def detach_campaign(request: Request, ident: UUID, value: DetachCharacterCampaign,
                        lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        character_id = 'character/' + str(ident)
        current = repository.authorize_campaign(principal, character_id, request.state.request_id)
        try:
            return repository.detach_campaign(principal, character_id, value,
                sheet_snapshot(request, lang, current['adapter_version']), request.state.request_id)
        except IntegrityError:
            repository.authorize_campaign(principal, character_id, request.state.request_id)
            return repository.detach_campaign(principal, character_id, value,
                sheet_snapshot(request, lang, current['adapter_version']), request.state.request_id)

    @app.delete('/api/v1/characters/{ident}')
    def archive(request: Request, ident: UUID, value: DetachCharacterCampaign,
                lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        character_id = 'character/' + str(ident)
        version = repository.archive_context(principal, character_id)
        try:
            return repository.archive(principal, character_id, value,
                sheet_snapshot(request, lang, version), request.state.request_id)
        except IntegrityError:
            version = repository.archive_context(principal, character_id)
            return repository.archive(principal, character_id, value,
                sheet_snapshot(request, lang, version), request.state.request_id)

    @app.post('/api/v1/characters/{ident}/continuations', status_code=201)
    def continuation(request: Request, ident: UUID, value: ContinueCharacter,
                     lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        """R-5: the owner continues the sheet in another campaign of its universe, as a new sheet."""
        character_id = 'character/' + str(ident)
        version = repository.continuation_context(principal, character_id, request.state.request_id)
        try:
            return repository.continue_character(principal, character_id, value,
                sheet_snapshot(request, lang, version), request.state.request_id)
        except IntegrityError:
            # A concurrent identical continuation committed its unique receipt first.
            repository.continuation_context(principal, character_id, request.state.request_id)
            return repository.continue_character(principal, character_id, value,
                sheet_snapshot(request, lang, version), request.state.request_id)

    @app.post('/api/v1/characters/{ident}/restore')
    def restore(request: Request, ident: UUID, value: RestoreCharacter,
                lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        character_id = 'character/' + str(ident)
        version = repository.archive_context(principal, character_id)
        try:
            return repository.restore(principal, character_id, value,
                sheet_snapshot(request, lang, version), request.state.request_id)
        except IntegrityError:
            version = repository.archive_context(principal, character_id)
            return repository.restore(principal, character_id, value,
                sheet_snapshot(request, lang, version), request.state.request_id)

    @app.patch('/api/v1/characters/{ident}/choices')
    def choices(request: Request, ident: UUID, value: UpdateChoices, lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        version = authorize(request, principal, ident)
        return repository.update_choices(principal, 'character/' + str(ident), value, snapshot(request, lang, version))

    @app.post('/api/v1/characters/{ident}/level-up')
    def level_up(request: Request, ident: UUID, value: LevelUp, lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        version = authorize(request, principal, ident)
        if value.change.get('hit_points', {'method': 'average'}) != {'method': 'average'}:
            # Un dé de vie lancé ne vient que de l'assistant, qui le tire côté serveur (lot 2).
            raise ValueError('Rolled hit points come from the level-up assistant')
        app.state.level_up.guard_direct(principal, 'character/' + str(ident), request.state.request_id)
        return repository.level_up(principal, 'character/' + str(ident), value.model_dump(), snapshot(request, lang, version))

    @app.post('/api/v1/characters/{ident}/rollback')
    def rollback(request: Request, ident: UUID, value: Rollback, lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        version = authorize(request, principal, ident)
        return repository.rollback(principal, 'character/' + str(ident), value.model_dump(), snapshot(request, lang, version))

    @app.post('/api/v1/characters/{ident}/state')
    def state(request: Request, ident: UUID, value: dict, lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        if value.get('kind') in ('equip', 'add_item', 'remove_item', 'grant_ability',
                                 'use_ability', 'remove_ability', 'restore_ability',
                                 'grant_item', 'confiscate_item', 'gift_out', 'gift_in',
                                 'force_out', 'force_in'):
            raise HTTPException(422)
        scope = 'characters:write' if value.get('kind') == 'initialize' else 'characters:state'
        version = authorize(request, principal, ident, scope)
        return repository.operate(principal, 'character/' + str(ident), value, snapshot(request, lang, version))

    @app.get('/api/v1/characters/{ident}/rules-context')
    def character_rules_context(request: Request, ident: UUID, principal=Depends(read_principal)):
        """Creature extract sent by the table to rpg-rules with every resolution (RM-2, RM-14 to RM-16)."""
        from rpg_characters.core.rules_context import get_resolution
        character = repository.authority(principal, 'character/' + str(ident), request.state.request_id)
        if character['edition_id'] != EDITION:
            from rpg_characters.core.character import Character, text_only
            with Session(repository.engine) as session:
                text_only(session.get(Character, character['id']))
            raise VersionConflict('Text-only sheet', 'text_only_sheet')
        resolution = get_resolution(rules, character['edition_id'], request_id=request.state.request_id)
        return repository.rules_context(principal, 'character/' + str(ident), request.state.request_id, resolution)

    def apply_effects(request, principal, ident, value, lang):
        """Apply the sheet's share of a resolution: spent slots and confirmed consumed items (RM-14, RM-16).
        Also applies the hidden effects of an item used blind (CDC Butin, BU-14)."""
        from uuid import uuid5
        if isinstance(value, dict):
            value = RulesEffects(**value)
        character_id = 'character/' + str(ident)
        value.operation()
        operations = rules_operations(value)
        version = authorize(request, principal, ident, 'characters:state')
        catalog = snapshot(request, lang, version)
        if not operations:
            character = repository.authority(principal, character_id, request.state.request_id)
            return {'id': character_id, 'version': character['version'], 'applied': [], 'state': None}
        result, applied = None, []
        for index, operation in enumerate(operations):
            body = operation | {'operation_id': str(uuid5(UUID(value.operation_id), str(index))),
                                'expected_version': value.expected_version + index}
            result = repository.operate(principal, character_id, body, catalog, request_id=request.state.request_id)
            applied.append({key: body[key] for key in body if key not in ('operation_id', 'expected_version')})
        return {'id': character_id, 'version': result['version'], 'applied': applied, 'state': result.get('state')}

    @app.post('/api/v1/characters/{ident}/rules-effects')
    def rules_effects(request: Request, ident: UUID, value: RulesEffects, lang: Literal['en', 'fr'] = 'en',
                      principal=Depends(mutation)):
        """Apply the sheet's share of a resolution: spent slots and confirmed consumed items (RM-14, RM-16)."""
        return apply_effects(request, principal, ident, value, lang)

    def check_effects(effects):
        rules_operations(RulesEffects(operation_id='00000000-0000-0000-0000-000000000000', expected_version=1,
                                      effects=effects, confirmed=True))

    from rpg_characters.api.party_inventory import register_party_inventory
    register_party_inventory(app, settings, repository, rules, apply_effects, check_effects, inventory_rules,
                             mutation=mutation)
    from rpg_characters.api.notebook import register_notebook
    register_notebook(app, repository, mutation=mutation)

    @app.post('/api/v1/characters/{ident}/abilities/operations')
    def ability_operation(request: Request, ident: UUID, value: AbilityOperation,
                          lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        character_id = 'character/' + str(ident)
        scope = ('characters:grant' if value.kind in ('grant_ability', 'restore_ability', 'remove_ability') else
                 'characters:state')
        character, source = repository.ability_context(principal, character_id, scope)
        if value.kind in ('grant_ability', 'restore_ability', 'remove_ability') and source not in ('human_gm', 'agent'):
            raise PermissionError('Forbidden')
        if source != 'player' and not value.reason:
            raise PermissionError('Forbidden')
        catalog = snapshot(request, lang, character.adapter_version)
        evidence = None
        if value.kind == 'grant_ability':
            ability = access.ability(character, value.ref, catalog, request.state.request_id)
            evidence = {'ability': {**ability, 'granted_by': principal['sub'], 'spent': 0}}
        elif value.kind == 'remove_ability':
            evidence = repository.ability_removal_evidence(character, value, request.state.request_id)
        return repository.operate(principal, character_id, value.model_dump(), catalog,
                                  server_context=evidence,
                                  require_sources={'human_gm', 'agent'} if value.kind in ('grant_ability', 'restore_ability', 'remove_ability')
                                  else None, request_id=request.state.request_id)

    @app.post('/api/v1/characters/{ident}/abilities/removal-approvals')
    def approve_ability_removal(request: Request, ident: UUID, value: ApproveAbilityRemoval,
                                principal=Depends(mutation)):
        return repository.approve_ability_removal(principal, 'character/' + str(ident),
                                                  value, request.state.request_id)

    @app.get('/api/v1/characters/{ident}/abilities')
    def abilities(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en',
                  principal=Depends(read_principal)):
        value = repository.visible(principal, 'character/' + str(ident), request.state.request_id, full=True)
        return {'items': value['state'].get('abilities', [])}

    @app.post('/api/v1/characters/{ident}/rest')
    def rest(request: Request, ident: UUID, value: RestDeclaration, lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        # Only the campaign GM (human or GM service) declares a rest; players cannot.
        version = authorize(request, principal, ident, 'characters:state')
        return repository.declare_rest(principal, 'character/' + str(ident), value, snapshot(request, lang, version))

    @app.post('/api/v1/characters/{ident}/inventory/operations')
    def inventory_operation(request: Request, ident: UUID, value: dict, lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        # Grants/effects require live campaign and codex validators; only equip is supported here.
        if value.get('kind') != 'equip':
            raise HTTPException(422)
        version = authorize(request, principal, ident)
        return repository.operate(principal, 'character/' + str(ident), value, snapshot(request, lang, version))

    @app.post('/api/v1/characters/{ident}/inventory/grants')
    def item_grant(request: Request, ident: UUID, value: ItemGrantOperation,
                   lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        character_id = 'character/' + str(ident)
        character, source = repository.ability_context(principal, character_id, 'characters:grant')
        if source not in ('human_gm', 'agent'):
            raise PermissionError('Forbidden')
        if value.kind == 'confiscate_item' and value.binding != 'free' and source != 'human_gm':
            raise PermissionError('Forbidden')
        catalog = snapshot(request, lang, character.adapter_version)
        evidence = None
        if value.kind == 'grant_item' and value.ref.startswith('codex:item/'):
            evidence = {'codex_item': access.item(character, value.ref, catalog, request.state.request_id)}
        try:
            return repository.operate(principal, character_id, value.model_dump(mode='json'),
                                      catalog, server_context=evidence,
                                      require_sources={'human_gm', 'agent'}, request_id=request.state.request_id)
        except IntegrityError:
            # Concurrent instance issuance or identical idempotent receipt.
            return repository.operate(principal, character_id, value.model_dump(mode='json'),
                                      catalog, server_context=evidence,
                                      require_sources={'human_gm', 'agent'}, request_id=request.state.request_id)

    @app.post('/api/v1/characters/{ident}/inventory/transfers')
    def transfer_item(request: Request, ident: UUID, value: TransferItem,
                      lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        return repository.transfer_item(principal, 'character/' + str(ident), value,
                                        lambda version: snapshot(request, lang, version),
                                        request.state.request_id)

    @app.post('/api/v1/characters/{ident}/inventory/quest-gift-approvals')
    def approve_quest_gift(request: Request, ident: UUID, value: TransferItem,
                           principal=Depends(mutation)):
        return repository.approve_quest_gift(principal, 'character/' + str(ident),
                                             value, request.state.request_id)

    @app.get('/api/v1/characters/{ident}/inventory')
    def inventory(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en',
                  limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), principal=Depends(read_principal)):
        value = repository.visible(principal, 'character/' + str(ident), request.state.request_id, full=True)
        items = value['state'].get('inventory', value['data'].get('creation', {}).get('equipment', {}).get('items', []))
        return {'items': items[offset:offset + limit], 'total': len(items), 'limit': limit, 'offset': offset}

    @app.get('/api/v1/characters/{ident}/history')
    def history(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en',
                limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), principal=Depends(read_principal)):
        character_id = 'character/' + str(ident)
        sheet = repository.visible(principal, character_id, request.state.request_id, full=True)
        with Session(engine) as session:
            rows = session.exec(select(Revision).where(Revision.character_id == character_id)
                                .order_by(Revision.version)).all()
            items = []
            for row in rows[offset:offset + limit]:
                item = row.model_dump(mode='json')
                if row.kind == 'creation':
                    receipt = session.exec(select(CreationReceipt).where(
                        CreationReceipt.actor_sub == row.actor_sub, CreationReceipt.operation_id == row.operation_id)).first()
                    if receipt is not None and receipt.result.get('id') == character_id:
                        item.update(campaign_ref=receipt.result.get('campaign_ref'), universe_ref=receipt.result.get('universe_ref'))
                    continuation = session.exec(select(ContinuationReceipt).where(
                        ContinuationReceipt.character_id == character_id)).first() if receipt is None else None
                    if continuation is not None and continuation.operation_id == row.operation_id:
                        item.update(campaign_ref=continuation.campaign_ref,
                                    universe_ref=continuation.result.get('universe_ref'))
                        if 'continued_from' in sheet:  # owner only, as on the sheet itself
                            item['continued_from'] = 'characters:' + continuation.source_id
                if row.kind == 'campaign':
                    binding = session.get(CampaignReceipt, character_id + '/' + row.operation_id)
                    if binding is None or binding.version != row.version:
                        raise ValueError('Missing campaign history')
                    item.update(campaign_ref=binding.campaign_ref, universe_ref=binding.universe_ref,
                                previous_universe_ref=binding.previous_universe_ref)
                if row.kind == 'level_up_cancel':
                    from rpg_characters.core.state_history import LevelUpCancellation
                    trace = session.get(LevelUpCancellation, character_id + '/' + row.operation_id)
                    if trace is None or trace.version != row.version:
                        raise ValueError('Missing level-up cancellation history')
                    item.update(reason=trace.reason, cancelled_version=trace.cancelled_version)
                if row.kind == 'detach_campaign':
                    receipt = session.get(DetachReceipt, character_id + '/' + row.operation_id)
                    if (receipt is None or receipt.version != row.version
                            or repository._digest(receipt.result) != receipt.result_sha256):
                        raise ValueError('Missing detach history')
                    item.update(previous_campaign_ref=receipt.campaign_ref,
                                campaign_ref=None, universe_ref=None)
                if row.kind == 'archive':
                    receipt = session.get(ArchiveReceipt, character_id + '/' + row.operation_id)
                    if (receipt is None or receipt.version != row.version
                            or repository._digest(receipt.result) != receipt.result_sha256):
                        raise ValueError('Missing archive history')
                    item['archived'] = True
                if row.kind == 'restore':
                    receipt = session.get(RestoreReceipt, character_id + '/' + row.operation_id)
                    if (receipt is None or receipt.version != row.version
                            or repository._digest(receipt.result) != receipt.result_sha256):
                        raise ValueError('Missing restore history')
                    item['restored'] = True
                    if receipt.result.get('detached'):
                        item.update(detached=True, previous_campaign_ref=receipt.result['previous_campaign_ref'],
                                    previous_universe_ref=receipt.result['previous_universe_ref'],
                                    detach_reason=receipt.result['detach_reason'],
                                    campaign_ref=None, universe_ref=None)
                if row.kind == 'portrait':
                    receipt = session.get(PortraitReceipt, character_id + '/' + row.operation_id)
                    if (receipt is None or receipt.result.get('version') != row.version
                            or repository._digest(receipt.result) != receipt.result_sha256):
                        raise ValueError('Missing portrait history')
                    item['portrait_asset'] = receipt.result.get('portrait_asset')
                items.append(item)
            return {'items': items,
                    'total': len(rows), 'limit': limit, 'offset': offset}

    @app.post('/api/v1/characters/{ident}/proposals', status_code=201)
    def propose(request: Request, ident: UUID, value: CreateProposal, lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        # Campaign GM (human or service) only; nothing changes until the owner decides.
        return repository.propose(principal, 'character/' + str(ident), value)

    @app.get('/api/v1/characters/{ident}/proposals')
    def proposals(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en',
                  status: Literal['pending', 'applied', 'already_done', 'rejected', 'failed'] | None = None,
                  limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), principal=Depends(read_principal)):
        return repository.proposals(principal, 'character/' + str(ident), request.state.request_id,
                                    status=status, limit=limit, offset=offset)

    @app.post('/api/v1/characters/{ident}/proposals/{proposal}/decision')
    def decide(request: Request, ident: UUID, proposal: UUID, value: DecideProposal,
               lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        character_id, proposal_id = 'character/' + str(ident), 'proposal/' + str(proposal)
        asset = repository.portrait_acceptance(principal, character_id, proposal_id) \
            if value.decision == 'accept' else None
        if asset is not None:
            # Nouveau portrait proposé par le MJ (direction artistique, lot 5) : chemin ordinaire du portrait, attesté
            # par media pour le propriétaire et la campagne de la fiche.
            update = UpdatePortrait(operation_id=value.operation_id, expected_version=value.expected_version,
                                    asset_ref=asset)
            context = repository.portrait_context(principal, character_id, update)
            media.verify(asset, context[0], context[1], request.state.request_id)
            return repository.decide(principal, character_id, proposal_id, value,
                                     sheet_snapshot(request, lang, context[2]), portrait=(update, context))
        version = authorize(request, principal, ident, 'characters:state')
        return repository.decide(principal, 'character/' + str(ident), 'proposal/' + str(proposal), value,
                                 snapshot(request, lang, version))

    @app.post('/api/v1/characters/{ident}/notes', status_code=201)
    def add_note(request: Request, ident: UUID, value: CreateNote, lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        return repository.add_note(principal, 'character/' + str(ident), value)

    @app.get('/api/v1/characters/{ident}/notes')
    def notes(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en',
              limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0), principal=Depends(read_principal)):
        return repository.notes(principal, 'character/' + str(ident), request.state.request_id, limit=limit, offset=offset)

    @app.post('/api/v1/characters/{ident}/rolls', status_code=201)
    def roll(request: Request, ident: UUID, value: RollRequest, lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        return repository.roll(principal, 'character/' + str(ident), value, request.state.request_id)

    @app.get('/api/v1/characters/{ident}/export')
    def export(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        value = repository.visible(principal, 'character/' + str(ident), request.state.request_id, full=True)
        return {'schema_version': '1', 'character': value}

    @app.get('/api/v1/characters/{ident}/pdf')
    def pdf(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en', ink: Literal['normal', 'light'] = 'normal',
            principal=Depends(read_principal)):
        """CDC Exports PDF, lot 0 (PDF-1, PDF-4, PDF-7): the sheet as a PDF, built in memory and never stored."""
        character_id, request_id = 'character/' + str(ident), request.state.request_id
        # Same reading as /export: the owner or the campaign GM (403 for another player, 404 otherwise).
        character = repository.visible(principal, character_id, request_id, full=True)
        labels: dict = {}
        entities, bonuses, roll, attribution, module = {}, None, None, None, None
        if character['adapter_version'].startswith(MODULE_ADAPTER):  # YVE-505: names and licence kept on the sheet
            provenance = character['derived']['provenance']
            labels, attribution = character['derived'].get('names') or {}, '{}, {}'.format(provenance['attribution'], provenance['license'])
            module = rules.module(character['edition_id'], lang, request_id)
        elif character['adapter_version'] != TEXT_ADAPTER:
            catalog = snapshot(request, lang, character['adapter_version'])
            labels, entities = catalog['data']['labels'], catalog['data']['mechanics']['entities']
            attribution = '{}, {}'.format(catalog['attribution'], catalog['license'])
            module = rules.module(character['edition_id'], lang, request_id)
            if character['data'].get('progression'):
                bonuses = repository.check_bonuses(principal, character_id, request_id)
                roll = repository.roll_options(principal, character_id, request_id, catalog=lambda _: catalog)
        model = pdf_export.sheet_model(character, lang=lang, labels=labels, entities=entities, bonuses=bonuses,
                                       roll=roll, portrait=pdf_portrait(principal, character, request_id),
                                       attribution=attribution, module=module)
        content = render_sheet(model, theme(universe_style(character.get('universe_ref')), ink))
        name = pdf_export.filename(character.get('name'), lang, ink)
        return Response(content, media_type='application/pdf', headers={
            'Content-Disposition': f'attachment; filename="{name}"', 'Cache-Control': 'no-store',
            'X-Content-Type-Options': 'nosniff'})

    def pdf_portrait(principal, character, request_id):
        """The portrait as the requester may see it: their own, or the one Media reveals to the GM; else none."""
        asset, campaign = character.get('portrait_asset'), character.get('campaign_ref')
        if not asset or principal.get('token_use') != 'user':
            return None
        try:
            if principal['sub'] == character['owner_sub']:
                content = portrait_media.file(principal['sub'], campaign, asset, request_id)[0]
            elif campaign:
                found = portrait_media.revealed_file(principal['sub'], campaign, asset, request_id)
                content = found[0] if found else None
            else:
                return None
        except (DependencyUnavailable, ValueError):
            return None  # a portrait is optional; a Media outage never blocks the export
        # As the image routes: a portrait or campaign changed during the Media call is left out.
        current = repository.visible(principal, character['id'], request_id, full=True)
        return content if (current['portrait_asset'], current['campaign_ref']) == (asset, campaign) else None
