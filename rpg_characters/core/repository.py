"""Authorization before serialization/pagination, and atomic HTTP creations."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from copy import deepcopy
import json
import secrets
from time import time
from datetime import datetime, timezone
from uuid import UUID, uuid4, uuid5

from typing import Annotated, Literal

from pydantic import Field, StrictBool, model_validator
from sqlalchemy import Column, JSON, UniqueConstraint, update, false
from sqlmodel import Field as SQLField, SQLModel, Session, select

from .character import Character, StrictModel, UnsupportedMechanics, TEXT_ADAPTER, TEXT_SHEET_MAX, TextSheet, module_sheet, sheet_mode, text_only
from .module_sheet import ModuleChoices
from .access import CampaignIncompatible, DependencyNotFound, DependencyUnavailable
from .creation import CompleteCreationChoices
from .history import Mutation, Revision, VersionConflict
from rpg_kit.identity import require_scope
from .mechanics import EDITION, validate_snapshot
from .observability import current_request_id
from .state_history import StateHistory, StateEvent, ItemInstance, QuestGiftApproval, ItemAudit
from .game_state import TransferLeg
from .table_flow import TableFlow

# Hub checks at the same time for one listing: enough for an account with 100 campaigns, without flooding the hub.
MEMBERSHIP_CHECKS = 8


class NewMutation(StrictModel):
    expected_version: int = Field(ge=0, le=0)
    operation_id: str = Field(min_length=36, max_length=36)


class CreateCharacter(NewMutation):
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default='', max_length=16000)
    universe_ref: str | None = Field(default=None, pattern=r'^codex:universe/[a-z0-9]+(?:[_-][a-z0-9]+)*$', max_length=128)
    campaign_ref: str | None = Field(default=None, pattern=r'^campaign/[a-z0-9]+(?:[_-][a-z0-9]+)*$', max_length=128)
    # Any other edition is a text-only sheet (R-4): no choices, only bounded free text; or, when its rules module
    # provides character creation, a sheet computed from that module (`module_choices`, YVE-505).
    edition_id: str = Field(default=EDITION, pattern=r'^[a-z0-9]+(?:[-_.][a-z0-9]+)*$', max_length=64)
    choices: CompleteCreationChoices | None = None
    text_sheet: str | None = Field(default=None, min_length=1, max_length=TEXT_SHEET_MAX)
    module_choices: ModuleChoices | None = None

    @model_validator(mode='after')
    def campaign_universe(self):
        if self.universe_ref is not None and self.campaign_ref is None:
            raise ValueError('An universe requires a campaign')
        if self.edition_id == EDITION:
            if self.choices is None or self.text_sheet is not None or self.module_choices is not None:
                raise ValueError('A rules sheet requires choices only')
        elif self.choices is not None or (self.text_sheet is None) == (self.module_choices is None):
            raise ValueError('A sheet of another edition requires text_sheet or module_choices only')
        elif self.text_sheet is not None:
            TextSheet(text_sheet=self.text_sheet)
        return self

    def variant(self):
        """The creation fields left out of the receipt hash: the unused variants (receipts written before R-4 and before
        rules-module sheets still replay)."""
        return ({'text_sheet', 'module_choices'} if self.choices is not None else
                {'choices', 'module_choices'} if self.text_sheet is not None else {'choices', 'text_sheet'})


class PregenBuild(StrictModel):
    class_ref: str = Field(pattern=r'^class/[a-z0-9]+(?:-[a-z0-9]+)*$', max_length=100)
    species_ref: str = Field(pattern=r'^species/[a-z0-9]+(?:-[a-z0-9]+)*$', max_length=100)
    background_ref: str = Field(pattern=r'^background/[a-z0-9]+(?:-[a-z0-9]+)*$', max_length=100)


class ModulePregenBuild(StrictModel):
    """Profile of a ready-made character of a rules-module edition (YVE-505): its ancestry instead of a species."""
    class_ref: str = Field(pattern=r'^class/[a-z0-9]+(?:-[a-z0-9]+)*$', max_length=100)
    ancestry_ref: str = Field(pattern=r'^ancestry/[a-z0-9]+(?:-[a-z0-9]+)*$', max_length=100)
    background_ref: str = Field(pattern=r'^background/[a-z0-9]+(?:-[a-z0-9]+)*$', max_length=100)
    heritage_ref: str | None = Field(default=None, pattern=r'^heritage/[a-z0-9]+(?:-[a-z0-9]+)*$', max_length=100)


class CreatePregen(NewMutation):
    """Personnage prêt : comme CreateCharacter, mais les choix sont calculés par le service depuis un profil."""
    name: str = Field(min_length=1, max_length=200)
    description: str = Field(default='', max_length=16000)
    universe_ref: str | None = Field(default=None, pattern=r'^codex:universe/[a-z0-9]+(?:[_-][a-z0-9]+)*$', max_length=128)
    campaign_ref: str | None = Field(default=None, pattern=r'^campaign/[a-z0-9]+(?:[_-][a-z0-9]+)*$', max_length=128)
    edition_id: str = Field(default=EDITION, pattern=r'^[a-z0-9]+(?:[-_.][a-z0-9]+)*$', max_length=64)
    build: PregenBuild | ModulePregenBuild

    @model_validator(mode='after')
    def edition_build(self):
        if isinstance(self.build, PregenBuild) != (self.edition_id == EDITION):
            raise ValueError('A 5e profile names a species, another edition an ancestry')
        return self


class SetCharacterCampaign(Mutation):
    campaign_ref: str = Field(pattern=r'^campaign/[a-z0-9]+(?:[_-][a-z0-9]+)*$', max_length=128)


class DetachCharacterCampaign(Mutation):
    pass


class ContinueCharacter(Mutation):
    """R-5: the owner's sheet continues, as a new sheet, in another campaign of the same universe."""
    campaign_ref: str = Field(pattern=r'^campaign/[a-z0-9]+(?:[_-][a-z0-9]+)*$', max_length=128)


class ContinuationReceipt(SQLModel, table=True):
    # Keyed by the new sheet; one live sheet per lineage and campaign is checked in continue_character.
    __table_args__ = (UniqueConstraint('actor_sub', 'operation_id'),)
    id: str = SQLField(primary_key=True)
    source_id: str = SQLField(index=True)
    character_id: str
    campaign_ref: str
    actor_sub: str
    operation_id: str
    request_sha256: str
    result: dict = SQLField(sa_column=Column(JSON, nullable=False))
    result_sha256: str


class RestoreCharacter(Mutation):
    # Explicit owner opt-in: when Hub says the campaign is gone, the owner is no
    # longer a member or the campaign no longer matches the sheet, restore the
    # sheet detached (private) instead of refusing. Never implied.
    detach_if_campaign_invalid: StrictBool = False


class CampaignReceipt(SQLModel, table=True):
    __table_args__ = (UniqueConstraint('character_id', 'version'),)
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(index=True)
    version: int
    actor_sub: str
    campaign_ref: str
    universe_ref: str
    previous_universe_ref: str | None = None
    request_sha256: str
    result: dict = SQLField(sa_column=Column(JSON, nullable=False))
    result_sha256: str


class DetachReceipt(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(index=True)
    campaign_ref: str
    actor_sub: str
    version: int
    request_sha256: str
    result: dict = SQLField(sa_column=Column(JSON, nullable=False))
    result_sha256: str


class ArchiveReceipt(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(index=True)
    actor_sub: str
    campaign_ref: str | None = None
    version: int
    request_sha256: str
    result: dict = SQLField(sa_column=Column(JSON, nullable=False))
    result_sha256: str


class RestoreReceipt(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(index=True)
    actor_sub: str
    campaign_ref: str | None = None
    version: int
    request_sha256: str
    result: dict = SQLField(sa_column=Column(JSON, nullable=False))
    result_sha256: str


class RestDeclaration(Mutation):
    """Rest declared by the campaign GM; characters stamps it as the journalised server proof."""
    kind: Literal['short', 'long']
    started_at: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    ended_at: Annotated[float, Field(ge=0, allow_inf_nan=False)]
    initial_hp: Annotated[int, Field(ge=0, le=1000000, strict=True)]
    sleep_seconds: Annotated[int, Field(ge=0, le=10**7, strict=True)]
    light_activity_seconds: Annotated[int, Field(ge=0, le=10**7, strict=True)] = 0
    interruptions: list[Annotated[str, Field(max_length=64)]] = Field(default_factory=list, max_length=32)
    resumed: bool = False

    def server_context(self):
        # The rest id is generated here and never taken from a client field.
        return {'rest_id': str(uuid4()), 'started_at': self.started_at, 'ended_at': self.ended_at,
                'initial_hp': self.initial_hp, 'sleep_seconds': self.sleep_seconds,
                'light_activity_seconds': self.light_activity_seconds,
                'interruptions': list(self.interruptions), 'resumed': self.resumed}


class UpdateChoices(Mutation):
    choices: CompleteCreationChoices


class UpdateMetadata(Mutation):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=16000)
    description_public: str | None = Field(default=None, max_length=8000)

    @model_validator(mode='after')
    def changed_fields(self):
        fields = self.model_fields_set - {'operation_id', 'expected_version'}
        if not fields or any(getattr(self, field) is None for field in fields):
            raise ValueError('Metadata fields required')
        return self


class UpdatePortrait(Mutation):
    asset_ref: str = Field(pattern=r'^media:asset/[0-9a-f-]{36}$', max_length=48)

    @model_validator(mode='after')
    def canonical_asset(self):
        asset_id = self.asset_ref.removeprefix('media:asset/')
        if self.asset_ref != 'media:asset/' + str(UUID(asset_id)):
            raise ValueError('Invalid asset reference')
        self.operation()
        return self


class MetadataReceipt(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    request_sha256: str
    result: dict = SQLField(sa_column=Column(JSON, nullable=False))
    result_sha256: str


class PortraitReceipt(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    request_sha256: str
    result: dict = SQLField(sa_column=Column(JSON, nullable=False))
    result_sha256: str


class CreationReceipt(SQLModel, table=True):
    __table_args__ = (UniqueConstraint('actor_sub', 'operation_id'),)
    id: str = SQLField(primary_key=True)
    actor_sub: str
    operation_id: str
    request_sha256: str
    result: dict = SQLField(sa_column=Column(JSON, nullable=False))


class AbilityRemovalApproval(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(index=True)
    operation_id: str
    expected_version: int
    ref: str
    voter_sub: str
    campaign_ref: str
    created_at: datetime = SQLField(default_factory=lambda: datetime.now(timezone.utc))


class ApproveAbilityRemoval(Mutation):
    ref: str = Field(pattern=r'^(rules:(feat|spell)/|codex:ability/)[a-z0-9]+(?:[-_][a-z0-9]+)*$', max_length=128)


class TransferItem(Mutation):
    kind: Literal['gift', 'force', 'reverse']
    recipient_id: str = Field(pattern=r'^character/[0-9a-f-]{36}$')
    recipient_expected_version: int = Field(ge=1)
    ref: str = Field(min_length=1, max_length=128)
    quantity: int = Field(ge=1, le=1000000)
    instance_id: str | None = Field(default=None, max_length=36)
    reason: str | None = Field(default=None, min_length=1, max_length=500)
    reverses_operation_id: str | None = Field(default=None, min_length=36, max_length=36)

    @model_validator(mode='after')
    def forced_reason(self):
        if self.kind in ('force', 'reverse') and not self.reason:
            raise ValueError('Forced transfer requires reason')
        if (self.kind == 'reverse') != (self.reverses_operation_id is not None):
            raise ValueError('Invalid reversal reference')
        if self.reverses_operation_id and self.reverses_operation_id != str(UUID(self.reverses_operation_id)):
            raise ValueError('Invalid reversal reference')
        if self.instance_id is not None and self.instance_id != str(UUID(self.instance_id)):
            raise ValueError('Invalid instance identifier')
        return self


class TransferReceipt(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    source_id: str = SQLField(index=True)
    recipient_id: str
    operation_id: str
    actor_sub: str
    source_version: int
    recipient_version: int
    request_sha256: str
    result: dict = SQLField(sa_column=Column(JSON, nullable=False))
    result_sha256: str


class TransferReversal(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    reversing_receipt_id: str


class CharacterRepository(StateHistory, TableFlow):
    def __init__(self, engine, access, combat_catalog=None, portrait_visibility=None,
                 portrait_visibility_batch=None):
        self.access = access
        self.combat_catalog = combat_catalog
        self.portrait_visibility = portrait_visibility
        self.portrait_visibility_batch = portrait_visibility_batch
        super().__init__(engine, state_authorizer=self.state_permission)
        SQLModel.metadata.create_all(engine, tables=[CreationReceipt.__table__, MetadataReceipt.__table__, PortraitReceipt.__table__, CampaignReceipt.__table__, DetachReceipt.__table__, ArchiveReceipt.__table__, RestoreReceipt.__table__, AbilityRemovalApproval.__table__, TransferReceipt.__table__, TransferReversal.__table__, ContinuationReceipt.__table__])
        self._init_table_flow()

    def state_permission(self, principal, character, scope):
        require_scope(principal, scope)
        if character.archived_at is not None:
            raise LookupError('Not found')
        if scope == 'characters:grant' and principal['token_use'] == 'service' and principal['sub'] != 'service/gm-agents':
            raise PermissionError('Forbidden')
        request_id = current_request_id() or str(uuid4())
        if self.access.check(principal, None, request_id) != 'active':
            raise PermissionError('Forbidden')
        human_owner = principal['token_use'] == 'user' and character.owner_sub == principal['sub']
        if character.campaign_ref is None:
            return 'player' if human_owner else None
        claimed = principal['campaigns'].get(character.campaign_ref)
        if claimed not in ('player', 'gm'):
            return None
        if self.access.check(principal, character.campaign_ref, request_id) != claimed:
            return None
        if human_owner:
            return 'player'
        if claimed == 'gm':
            return 'human_gm' if principal['token_use'] == 'user' else 'agent'
        return None

    def full(self, character, catalogs=None):
        """``catalogs``: shared by the sheets of one listing, so the same large catalogue is read and validated once."""
        result = deepcopy(character.model_dump(mode='json')) | {'sheet_mode': sheet_mode(character)}
        if module_sheet(character):
            from .module_sheet import combat
            result['combat'] = combat(character)
        elif self.combat_catalog is not None and result['sheet_mode'] == 'rules':
            from .combat import combat_snapshot
            if catalogs is None:
                result['combat'] = combat_snapshot(character, self.combat_catalog(character))
            else:
                key = (character.edition_id, character.adapter_version)
                if key not in catalogs:
                    snapshot = self.combat_catalog(character)
                    catalogs[key] = validate_snapshot(snapshot, character.edition_id, snapshot.get('lang', 'en'),
                                                      version=character.adapter_version)
                result['combat'] = combat_snapshot(character, catalogs[key], validated=True)
        return result

    def public(self, character, principal, request_id, *, portrait_revealed=None):
        origin = character.data.get('creation', character.data)
        result = {'id': character.id, 'name': character.name,
                'description_public': character.description_public,
                'level': character.derived.get('total_level', origin.get('level')),
                'class_ref': origin.get('class_ref'), 'species_ref': origin.get('species_ref'),
                'sheet_mode': sheet_mode(character)}
        if (self._portrait_revealed(character, principal, request_id)
                if portrait_revealed is None else portrait_revealed):
            result['portrait_asset'] = character.portrait_asset
            result['portrait_revealed'] = True
        return result

    def _portrait_revealed(self, character, principal, request_id):
        if (not character.portrait_asset or not character.campaign_ref
                or not self.portrait_visibility or principal['token_use'] != 'user'):
            return False
        try:
            return self.portrait_visibility(principal['sub'], character.campaign_ref,
                                            character.portrait_asset, request_id)
        except DependencyUnavailable:
            # A portrait is optional; a Media outage must not hide the sheet.
            return False

    @staticmethod
    def owner_only(result, character, principal):
        # R-5 lineage links the owner's sheets across campaigns: never shown to the new campaign's GM or services.
        if principal.get('token_use') != 'user' or principal.get('sub') != character.owner_sub:
            result.pop('continued_from', None)
        return result

    def view(self, character, permission, principal, request_id, *, portrait_revealed=None, catalogs=None):
        if permission != 'full':
            return self.public(character, principal, request_id, portrait_revealed=portrait_revealed)
        result = self.owner_only(self.full(character, catalogs), character, principal)
        if (character.owner_sub != principal['sub'] and
                (self._portrait_revealed(character, principal, request_id)
                 if portrait_revealed is None else portrait_revealed)):
            result['portrait_revealed'] = True
        return result

    def current_roles(self, principal, rows, request_id):
        """Fresh role in each campaign of these sheets: one hub check per campaign, a few at a time. Any hub failure
        refuses the whole listing, as a check per sheet did."""
        campaigns = sorted({row.campaign_ref for row in rows if row.campaign_ref is not None
                            and principal['campaigns'].get(row.campaign_ref) in ('player', 'gm')})
        if len(campaigns) < 2:
            return {ref: self.access.check(principal, ref, request_id) for ref in campaigns}
        with ThreadPoolExecutor(min(MEMBERSHIP_CHECKS, len(campaigns)), 'membership') as pool:
            checks = [pool.submit(copy_context().run, self.access.check, principal, ref, request_id) for ref in campaigns]
            try:
                return dict(zip(campaigns, [check.result() for check in checks]))
            finally:
                for check in checks:
                    check.cancel()

    def permission(self, character, principal, request_id, *, roles=None):
        """``roles``: result of ``current_roles`` in this same request; without it, the hub is asked here."""
        require_scope(principal, 'characters:read')
        if character.archived_at is not None:
            return None
        if character.campaign_ref is None:
            return 'full' if principal['token_use'] == 'user' and character.owner_sub == principal['sub'] else None
        claimed = principal['campaigns'].get(character.campaign_ref)
        if claimed not in ('player', 'gm'):
            return None
        current = (self.access.check(principal, character.campaign_ref, request_id) if roles is None
                   else roles.get(character.campaign_ref))
        if current != claimed:
            return None
        if principal['token_use'] == 'service':
            return 'full' if current == 'gm' else None
        return 'full' if current == 'gm' or character.owner_sub == principal['sub'] else 'public'

    def visible(self, principal, character_id, request_id, *, full=False):
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            permission = self.permission(character, principal, request_id) if character else None
            if permission is None:
                raise LookupError('Not found')
            if full and permission != 'full':
                raise PermissionError('Forbidden')
            if full:
                return self.owner_only(self.full(character), character, principal)
            return self.view(character, permission, principal, request_id)

    def authority(self, principal, character_id, request_id):
        # Fresh authorization metadata, not a gameplay sheet and never a cache lease.
        # Select no JSON payload; repeated guards need neither combat catalog nor state.
        from types import SimpleNamespace
        fields = ('id','owner_sub','campaign_ref','edition_id','universe_ref','name','archived_at','version')
        with Session(self.engine) as session:
            row = session.exec(select(*(getattr(Character, key) for key in fields)).where(Character.id == character_id)).first()
            if row is None:
                raise LookupError('Not found')
            character = SimpleNamespace(**dict(zip(fields, row)))
            permission = self.permission(character, principal, request_id)
            if permission is None:
                raise LookupError('Not found')
            if permission != 'full':
                raise PermissionError('Forbidden')
            return {key:getattr(character,key) for key in fields if key != 'archived_at'}

    def check_bonus(self, principal, character_id, check, request_id):
        from .checks import check_bonus
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            permission = self.permission(character, principal, request_id) if character else None
            if permission is None:
                raise LookupError('Not found')
            if permission != 'full':
                raise PermissionError('Forbidden')
            text_only(character)
            return check_bonus(character, self.combat_catalog(character), check)

    def rules_context(self, principal, character_id, request_id, resolution):
        from .rules_context import rules_context
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            permission = self.permission(character, principal, request_id) if character else None
            if permission is None:
                raise LookupError('Not found')
            if permission != 'full':
                raise PermissionError('Forbidden')
            text_only(character)
            return rules_context(character, self.combat_catalog(character), resolution)

    def check_bonuses(self, principal, character_id, request_id):
        from .checks import check_bonuses
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            permission = self.permission(character, principal, request_id) if character else None
            if permission is None:
                raise LookupError('Not found')
            if permission != 'full':
                raise PermissionError('Forbidden')
            text_only(character)
            return check_bonuses(character, self.combat_catalog(character))

    def roll_options(self, principal, character_id, request_id, catalog=None, module=None):
        """`catalog` reads the pinned catalogue in the caller's language, for weapon names; `module` reads the rules
        module of the character's edition in that language, for check labels."""
        from .roll_options import roll_options
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            permission = self.permission(character, principal, request_id) if character else None
            if permission is None:
                raise LookupError('Not found')
            if permission != 'full':
                raise PermissionError('Forbidden')
            text_only(character)
            return roll_options(character, (catalog or self.combat_catalog)(character), module=module(character) if module else None)

    def archived_page(self, principal, request_id, *, limit, offset, universe_ref=None, campaign_ref=None):
        """The human owner's own tombstones, so one can be chosen for restore.

        Never reachable for another role: the SQL filter is the authenticated
        owner, a live account check precedes it, and the normal listing (and its
        total) keeps excluding every archived row."""
        require_scope(principal, 'characters:read')
        if principal.get('token_use') != 'user' or not principal.get('sub', '').startswith('user/'):
            raise PermissionError('Forbidden')
        if self.access.check(principal, None, request_id) != 'active':
            raise PermissionError('Forbidden')
        with Session(self.engine) as session:
            query = select(Character).where(Character.archived_at.is_not(None),
                                            Character.owner_sub == principal['sub']).order_by(Character.id)
            if universe_ref is not None:
                query = query.where(Character.universe_ref == universe_ref)
            if campaign_ref is not None:
                query = query.where(Character.campaign_ref == campaign_ref)
            rows = session.exec(query).all()
            items = [self.public(row, principal, request_id, portrait_revealed=False) | {
                         'version': row.version, 'campaign_ref': row.campaign_ref,
                         'universe_ref': row.universe_ref, 'archived': True,
                         'archived_at': row.archived_at.isoformat() if row.archived_at else None}
                     for row in rows[offset:offset + limit]]
            return {'items': items, 'total': len(rows), 'limit': limit, 'offset': offset}

    def page(self, principal, request_id, *, limit, offset, universe_ref=None, campaign_ref=None):
        require_scope(principal, 'characters:read')
        with Session(self.engine) as session:
            query = select(Character).where(Character.archived_at.is_(None)).order_by(Character.id)
            if universe_ref is not None:
                query = query.where(Character.universe_ref == universe_ref)
            if campaign_ref is not None:
                query = query.where(Character.campaign_ref == campaign_ref)
            # Restrict candidates in SQL, then fresh membership before total and pagination.
            campaigns = list(principal['campaigns'])
            own = Character.owner_sub == principal['sub'] if principal['token_use'] == 'user' else false()
            query = query.where(own | Character.campaign_ref.in_(campaigns))
            rows = session.exec(query).all()
            roles = self.current_roles(principal, rows, request_id)
            authorized = []
            for row in rows:
                permission = self.permission(row, principal, request_id, roles=roles)
                if permission:
                    authorized.append((row, permission))
            selected = authorized[offset:offset + limit]
            visible_portraits = set()
            if self.portrait_visibility_batch and principal['token_use'] == 'user':
                entries = [{'asset_ref': row.portrait_asset, 'campaign_ref': row.campaign_ref}
                           for row, _ in selected if row.owner_sub != principal['sub']
                           and row.portrait_asset and row.campaign_ref]
                if entries:
                    try:
                        visible_portraits = self.portrait_visibility_batch(principal['sub'], entries, request_id)
                    except DependencyUnavailable:
                        pass
            catalogs = {}
            items = [self.view(row, permission, principal, request_id, catalogs=catalogs,
                               portrait_revealed=(row.portrait_asset in visible_portraits
                                                  if self.portrait_visibility_batch else None))
                     for row, permission in selected]
            return {'items': items, 'total': len(authorized),
                    'limit': limit, 'offset': offset}

    def authorize_mutation(self, principal, request_id, *, character_id=None, scope='characters:write'):
        require_scope(principal, scope)
        if character_id is not None:
            with Session(self.engine) as session:
                character, _, _ = self._state_owned(session, character_id, principal, scope)
                return character.adapter_version
        self._actor(principal, scope)
        if self.access.check(principal, None, request_id) != 'active':
            raise PermissionError('Forbidden')

    def ability_context(self, principal, character_id, scope):
        with Session(self.engine) as session:
            character, _, source = self._state_owned(session, character_id, principal, scope)
            if character.campaign_ref is None:
                raise LookupError('Not found')
            text_only(character)
            return character, source

    def approve_quest_gift(self, principal, source_id, value, request_id):
        if value.kind != 'gift' or value.instance_id is None:
            raise ValueError('A quest gift requires a marked instance')
        with Session(self.engine) as session:
            source, actor, actor_source = self._state_owned(session, source_id, principal, 'characters:grant')
            if actor_source != 'human_gm':
                raise PermissionError('Human GM approval required')
            recipient = session.get(Character, value.recipient_id)
            if (recipient is None or recipient.archived_at is not None or not source.campaign_ref
                    or recipient.campaign_ref != source.campaign_ref
                    or source.version != value.expected_version
                    or recipient.version != value.recipient_expected_version):
                raise VersionConflict('Stale or incompatible quest gift')
            slot = next((item for item in source.state.get('inventory', [])
                         if item['ref'] == value.ref and item.get('instance_id') == value.instance_id), None)
            if slot is None or slot.get('binding') != 'quest' or value.quantity != 1:
                raise ValueError('Quest instance not available')
            if self.access.check({'sub': recipient.owner_sub}, source.campaign_ref, request_id) not in ('gm','player'):
                raise LookupError('Not found')
            key = source_id + '/' + value.operation()
            digest = self._digest(value.model_dump(mode='json'))
            existing = session.get(QuestGiftApproval, key)
            if existing:
                if existing.request_sha256 != digest or existing.approver_sub != actor:
                    raise VersionConflict('Conflicting quest approval')
            else:
                session.add(QuestGiftApproval(id=key, source_id=source_id,
                            recipient_id=recipient.id, campaign_ref=source.campaign_ref,
                            operation_id=value.operation(), request_sha256=digest,
                            approver_sub=actor))
                session.commit()
            return {'approved': True, 'operation_id': value.operation()}

    def transfer_item(self, principal, source_id, value, catalog_for, request_id):
        """Two linked state revisions and the instance registry commit together."""
        operation = value.operation()
        request_hash = self._digest(value.model_dump(mode='json'))
        with Session(self.engine) as session:
            source, actor, actor_source = self._state_owned(
                session, source_id, principal,
                'characters:write' if value.kind == 'gift' else 'characters:grant')
            if value.kind == 'gift' and actor_source != 'player':
                raise PermissionError('Forbidden')
            if value.kind in ('force', 'reverse') and actor_source not in ('human_gm', 'agent'):
                raise PermissionError('Forbidden')
            if value.kind == 'reverse' and actor_source != 'human_gm':
                raise PermissionError('Only a human GM may reverse a transfer')
            target = session.get(Character, value.recipient_id)
            if (target is None or target.archived_at is not None or target.id == source.id or not source.campaign_ref
                    or target.campaign_ref != source.campaign_ref):
                raise LookupError('Not found')
            if self.access.check({'sub': target.owner_sub}, target.campaign_ref, request_id) not in ('player', 'gm'):
                raise LookupError('Not found')
            source_adapter = self._trusted(source, catalog_for(source.adapter_version))
            target_adapter = self._trusted(target, catalog_for(target.adapter_version))
            self._replay(session, source, source_adapter)
            self._replay(session, target, target_adapter)
            original_receipt = None
            original_id = None
            if value.kind == 'reverse':
                original_id = target.id + '/' + value.reverses_operation_id
                original_receipt = session.get(TransferReceipt, original_id)
                original_event = session.exec(select(StateEvent).where(
                    StateEvent.character_id == target.id,
                    StateEvent.operation_id == value.reverses_operation_id)).first()
                if (original_receipt is None or original_event is None
                        or original_receipt.recipient_id != source.id
                        or original_event.kind not in ('gift_out', 'force_out')
                        or any(original_event.request.get(key) != value.model_dump(mode='json').get(key)
                               for key in ('ref', 'quantity', 'instance_id'))):
                    raise ValueError('Invalid transfer to reverse')
            instance = str(value.instance_id) if value.instance_id else None
            slot = next((row for row in source.state.get('inventory', [])
                         if row['ref'] == value.ref and row.get('instance_id') == instance), None)
            binding = slot.get('binding', 'free') if slot else None
            if value.kind in ('force', 'reverse') and binding in ('quest', 'bound') and actor_source != 'human_gm':
                raise PermissionError('A human GM must move marked items')
            if value.kind == 'gift' and binding == 'quest':
                approval = session.get(QuestGiftApproval, source.id + '/' + operation)
                if (approval is None or approval.request_sha256 != request_hash
                        or approval.recipient_id != target.id or approval.campaign_ref != source.campaign_ref
                        or self.access.check({'sub': approval.approver_sub}, source.campaign_ref, request_id) != 'gm'):
                    raise PermissionError('Current GM approval required')
            receipt_id = source.id + '/' + operation
            prior = session.get(TransferReceipt, receipt_id)
            if prior is not None:
                if (prior.request_sha256 != request_hash or prior.actor_sub != actor
                        or prior.recipient_id != target.id or self._digest(prior.result) != prior.result_sha256):
                    raise VersionConflict('Conflicting transfer')
                historic = session.exec(select(StateEvent).where(
                    StateEvent.character_id == source.id,
                    StateEvent.operation_id == operation)).first()
                if historic is None:
                    raise ValueError('Missing transfer journal')
                if historic.request.get('binding') == 'quest' and value.kind == 'gift':
                    approval = session.get(QuestGiftApproval, receipt_id)
                    if (approval is None or approval.request_sha256 != request_hash
                            or not approval.approver_sub.startswith('user/')):
                        raise ValueError('Missing historical GM approval')
                return deepcopy(prior.result)
            if original_id is not None and session.get(TransferReversal, original_id) is not None:
                raise VersionConflict('Transfer already reversed')
            if source.version != value.expected_version or target.version != value.recipient_expected_version:
                raise VersionConflict('Stale version')
            if slot is None or slot['quantity'] < value.quantity:
                raise ValueError('Item not available')
            if value.kind == 'gift' and binding == 'bound':
                raise PermissionError('Marked item cannot be gifted')
            if instance:
                registered = session.get(ItemInstance, instance)
                if (registered is None or registered.retired or registered.holder_id != source.id
                        or registered.campaign_ref != source.campaign_ref or registered.ref != value.ref
                        or registered.binding != binding):
                    raise ValueError('Item instance registry mismatch')
                registered.holder_id = target.id
                session.add(registered)
            legs = []
            for current, peer, direction, adapter in (
                (source, target, 'out', source_adapter), (target, source, 'in', target_adapter)):
                leg = TransferLeg(kind=('force' if value.kind == 'reverse' else value.kind) + '_' + direction,
                                  peer_character=peer.id,
                                  ref=value.ref, quantity=value.quantity, binding=binding,
                                  instance_id=value.instance_id, codex_item=slot.get('codex_item'),
                                  reason=value.reason, reverses_operation_id=value.reverses_operation_id,
                                  approval_sha256=request_hash if value.kind == 'gift' and binding == 'quest' else None,
                                  expected_version=current.version, operation_id=operation)
                payload = leg.model_dump(mode='json')
                state = adapter.apply(current.state, leg)
                legs.append((current, state, leg, payload))
            # Hub may revoke a campaign grant while catalogues and histories are read.
            self._state_owned(session, source_id, principal,
                              'characters:write' if value.kind == 'gift' else 'characters:grant')
            if self.access.check({'sub': target.owner_sub}, target.campaign_ref, request_id) not in ('player', 'gm'):
                raise LookupError('Not found')
            if value.kind == 'gift' and binding == 'quest':
                approval = session.get(QuestGiftApproval, source.id + '/' + operation)
                if (approval is None or self.access.check({'sub': approval.approver_sub},
                        source.campaign_ref, request_id) != 'gm'):
                    raise PermissionError('Current GM approval required')
            for current, state, leg, payload in sorted(legs, key=lambda entry: entry[0].id):
                updated = session.execute(update(Character).where(
                    Character.id == current.id, Character.version == leg.expected_version,
                    Character.campaign_ref == source.campaign_ref).values(
                    state=state, version=leg.expected_version + 1,
                    updated_at=datetime.now(timezone.utc)))
                if updated.rowcount != 1:
                    raise VersionConflict('Stale version')
                session.refresh(current)
                self._append(session, current, actor, operation, 'state:' + leg.kind, self._digest(payload))
                session.add(StateEvent(id='state-event/' + str(uuid4()), character_id=current.id,
                                       version=current.version, actor_sub=actor,
                                       actor_source=actor_source, operation_id=operation,
                                       kind=leg.kind, request=payload))
                session.add(ItemAudit(id=current.id + '/' + operation, character_id=current.id,
                                      operation_id=operation, version=current.version,
                                      request_id=request_id,
                                      service=actor if actor_source == 'agent' else None,
                                      reason=leg.reason))
            result = {'transfer_id': operation, 'reversed_transfer_id': value.reverses_operation_id,
                      'source': {'id': source.id, 'version': source.version},
                      'recipient': {'id': target.id, 'version': target.version}}
            session.add(TransferReceipt(id=receipt_id, source_id=source.id,
                                        recipient_id=target.id, operation_id=operation,
                                        actor_sub=actor, source_version=source.version,
                                        recipient_version=target.version,
                                        request_sha256=request_hash, result=result,
                                        result_sha256=self._digest(result)))
            if original_id is not None:
                session.add(TransferReversal(id=original_id, reversing_receipt_id=receipt_id))
            session.commit()
            return result

    def approve_ability_removal(self, principal, character_id, value, request_id):
        if principal.get('token_use') != 'user':
            raise PermissionError('Forbidden')
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            permission = self.permission(character, principal, request_id) if character else None
            if permission is None or not character.campaign_ref:
                raise LookupError('Not found')
            if principal['sub'] != character.owner_sub and principal['campaigns'].get(character.campaign_ref) != 'player':
                raise PermissionError('Forbidden')
            if character.version != value.expected_version:
                raise VersionConflict('Stale version')
            if not any(row.get('ref') == value.ref for row in character.state.get('abilities', [])):
                raise ValueError('Ability not granted')
            key = character_id + '/' + value.operation() + '/' + principal['sub']
            existing = session.get(AbilityRemovalApproval, key)
            if existing:
                if (existing.ref != value.ref or existing.expected_version != value.expected_version
                        or existing.campaign_ref != character.campaign_ref):
                    raise VersionConflict('Conflicting approval')
                return {'approved': True, 'operation_id': value.operation()}
            session.add(AbilityRemovalApproval(id=key, character_id=character_id,
                        operation_id=value.operation(), expected_version=value.expected_version,
                        ref=value.ref, voter_sub=principal['sub'], campaign_ref=character.campaign_ref))
            session.commit()
            return {'approved': True, 'operation_id': value.operation()}

    def ability_removal_evidence(self, character, value, request_id):
        players = self.access.campaign_players(character.campaign_ref, request_id)
        with Session(self.engine) as session:
            approvals = session.exec(select(AbilityRemovalApproval).where(
                AbilityRemovalApproval.character_id == character.id,
                AbilityRemovalApproval.operation_id == value.operation(),
                AbilityRemovalApproval.expected_version == value.expected_version,
                AbilityRemovalApproval.ref == value.ref,
                AbilityRemovalApproval.campaign_ref == character.campaign_ref)).all()
            voters = {row.voter_sub for row in approvals}
            owner_current = (character.owner_sub in voters and
                             self.access.check({'sub': character.owner_sub}, character.campaign_ref, request_id) in ('gm', 'player'))
            if not owner_current and (not players or not players <= voters):
                raise PermissionError('Ability removal requires owner or unanimous players')
            return {'approval': {'owner': character.owner_sub, 'players': sorted(players),
                                 'voters': sorted(voters)}}

    def update_metadata(self, principal, character_id, value, catalog):
        operation = value.operation()
        request_hash = self._digest({'kind': 'metadata', **value.model_dump(exclude_unset=True)})
        receipt_id = character_id + '/' + operation
        with Session(self.engine) as session:
            character, actor, _ = self._state_owned(session, character_id, principal, 'characters:write')
            self._verified(session, character, catalog)
            previous = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                          Revision.operation_id == operation)).first()
            if previous:
                receipt = session.get(MetadataReceipt, receipt_id)
                if (previous.kind != 'metadata' or previous.actor_sub != actor
                        or previous.request_sha256 != request_hash or receipt is None
                        or receipt.request_sha256 != request_hash):
                    raise VersionConflict('Conflicting operation')
                if self._digest(receipt.result) != receipt.result_sha256:
                    raise ValueError('Invalid metadata receipt')
                return deepcopy(receipt.result)
            if character.version != value.expected_version:
                raise VersionConflict('Stale version')
            changes = value.model_dump(exclude_unset=True, exclude={'expected_version', 'operation_id'})
            changed = session.execute(update(Character).where(Character.id == character_id,
                                      Character.owner_sub == actor,
                                      Character.campaign_ref == character.campaign_ref,
                                      Character.version == value.expected_version).values(
                                          **changes, version=value.expected_version + 1,
                                          updated_at=datetime.now(timezone.utc)))
            if changed.rowcount != 1:
                raise VersionConflict('Stale version')
            session.refresh(character)
            self._append(session, character, actor, operation, 'metadata', request_hash)
            result = self.full(character)
            session.add(MetadataReceipt(id=receipt_id, request_sha256=request_hash,
                                        result=result, result_sha256=self._digest(result)))
            session.commit()
            return result

    def portrait_owner_context(self, principal, character_id, *, write=False, universe=False):
        """Fresh character authority for media operations; never trust browser owner fields."""
        with Session(self.engine) as session:
            character, actor, source = self._state_owned(
                session, character_id, principal, 'characters:write' if write else 'characters:read')
            if source != 'player' or actor != character.owner_sub:
                raise PermissionError('Forbidden')
            if universe:
                return actor, character.campaign_ref, character.universe_ref
            return actor, character.campaign_ref, character.portrait_asset

    def portrait_revealed_context(self, principal, character_id, request_id):
        """Resolve a campaign portrait for a human viewer; Media decides visibility."""
        require_scope(principal, 'characters:read')
        if principal['token_use'] != 'user':
            raise PermissionError('Forbidden')
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            if character is None or self.permission(character, principal, request_id) is None:
                raise LookupError('Not found')
            if not character.campaign_ref or not character.portrait_asset:
                raise LookupError('Not found')
            return principal['sub'], character.campaign_ref, character.portrait_asset

    def portrait_context(self, principal, character_id, value):
        with Session(self.engine) as session:
            character, actor, source = self._state_owned(session, character_id, principal, 'characters:write')
            if source != 'player':
                raise PermissionError('Forbidden')
            previous = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                          Revision.operation_id == value.operation_id)).first()
            if previous is None and character.version != value.expected_version:
                raise VersionConflict('Stale version')
            return actor, character.campaign_ref, character.adapter_version

    def update_portrait(self, principal, character_id, value, catalog, context, *, previous_portrait=None, close=None):
        """`close` : clôture, dans la même transaction, d'une proposition de portrait du MJ (lot 5) ; si le portrait
        n'est plus `previous_portrait`, rien n'est écrit et la proposition est close « déjà fait »."""
        operation = value.operation()
        request_hash = self._digest({'kind': 'portrait', **value.model_dump()})
        receipt_id = character_id + '/' + operation
        owner, campaign, adapter_version = context
        with Session(self.engine) as session:
            # Fresh authorization after media I/O, with compare-and-swap at the write boundary.
            character, actor, source = self._state_owned(session, character_id, principal, 'characters:write')
            if (source != 'player' or actor != owner or character.owner_sub != owner
                    or character.campaign_ref != campaign or character.adapter_version != adapter_version):
                raise VersionConflict('Character changed during attestation')
            self._verified(session, character, catalog)
            previous = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                          Revision.operation_id == operation)).first()
            if previous:
                receipt = session.get(PortraitReceipt, receipt_id)
                if (previous.kind != 'portrait' or previous.actor_sub != actor
                        or previous.request_sha256 != request_hash or receipt is None
                        or receipt.request_sha256 != request_hash
                        or self._digest(receipt.result) != receipt.result_sha256):
                    raise VersionConflict('Conflicting operation')
                return deepcopy(receipt.result)
            if close is not None and character.portrait_asset != previous_portrait:
                close(session, outcome='already_done')
                session.commit()
                return self.full(character)
            if character.version != value.expected_version:
                raise VersionConflict('Stale version')
            changed = session.execute(update(Character).where(Character.id == character_id,
                                      Character.owner_sub == owner,
                                      Character.campaign_ref == campaign,
                                      Character.version == value.expected_version).values(
                                          portrait_asset=value.asset_ref,
                                          version=value.expected_version + 1,
                                          updated_at=datetime.now(timezone.utc)))
            if changed.rowcount != 1:
                raise VersionConflict('Stale version')
            session.refresh(character)
            self._append(session, character, actor, operation, 'portrait', request_hash)
            result = self.full(character)
            session.add(PortraitReceipt(id=receipt_id, request_sha256=request_hash,
                                        result=result, result_sha256=self._digest(result)))
            if close is not None:
                close(session, character.version)
            session.commit()
            return result

    def _verified(self, session, character, catalog):
        """Replay a rules sheet; a text-only sheet only proves its bounded text and empty mechanics."""
        if sheet_mode(character) == 'text':
            TextSheet.model_validate(character.data)
            if character.derived != {} or character.edition_id == EDITION:
                raise ValueError('Invalid text-only sheet')
            return
        if module_sheet(character):
            # Computed once at creation from the module the sheet adopted; only its stored choices are checked here.
            if set(character.data) != {'module_choices'} or not character.derived or character.edition_id == EDITION:
                raise ValueError('Invalid rules-module sheet')
            ModuleChoices.model_validate(character.data['module_choices'])
            return
        self._replay(session, character, self._trusted(character, catalog))

    def create_http(self, principal, value, catalog):
        """`value.universe_ref` is the universe the caller resolved with authorize_creation; it is checked again, once,
        before the receipt or the new sheet is returned (each full check costs five hub/codex reads)."""
        operation = Mutation(expected_version=1, operation_id=value.operation_id).operation()
        # Unused variant fields stay out of the hash: receipts written before R-4 still replay.
        creation_payload = value.model_dump(exclude={'description', *value.variant()})
        if value.description: creation_payload['description'] = value.description
        request_hash = self._digest({'kind': 'creation', **creation_payload})
        actor = self._actor(principal, 'characters:write')
        with Session(self.engine) as session:
            previous = session.exec(select(CreationReceipt).where(CreationReceipt.actor_sub == actor,
                                                                  CreationReceipt.operation_id == operation)).first()
            if previous:
                if previous.request_sha256 != request_hash:
                    raise VersionConflict('Conflicting operation')
                created = session.get(Character, previous.result.get('id'))
                if created is None or created.archived_at is not None:
                    raise LookupError('Not found')
                self._authorize_target(principal, value)
                return deepcopy(previous.result)
            if value.module_choices is not None:
                # `catalog`: the module's facets (characters.py `creation_module`), read for this creation.
                from .module_sheet import build
                creation, envelope = catalog['character_creation'], catalog['envelope']
                data, derived = build(value.module_choices.model_dump(), creation, catalog['abilities_skills'],
                                      module=envelope['module'], license=envelope['license'],
                                      attribution=envelope['attribution'], names=creation.get('names') or {})
                versions = {'adapter_version': 'module-' + envelope['module']['version'],
                            'mechanics_sha256': envelope['module']['sha256']}
            elif value.text_sheet is None:
                adapter = self._adapter(catalog, actor)
                data, derived = adapter.create(value.choices.model_dump())
                versions = {'adapter_version': adapter.catalog['version'], 'mechanics_sha256': adapter.catalog['sha256']}
            else:
                data, derived = {'text_sheet': value.text_sheet}, {}
                versions = {'adapter_version': TEXT_ADAPTER, 'mechanics_sha256': ''}
            # Creation may perform substantial catalogue validation. Refresh
            # target authority at the write boundary, including retries above.
            self._authorize_target(principal, value)
            character = Character(id='character/' + str(uuid4()), owner_sub=actor,
                                  name=value.name, description=value.description, universe_ref=value.universe_ref, campaign_ref=value.campaign_ref, data=data,
                                  derived=derived, edition_id=value.edition_id, **versions)
            session.add(character)
            self._append(session, character, actor, operation, 'creation', request_hash)
            result = self.full(character)
            session.add(CreationReceipt(id=str(uuid4()), actor_sub=actor, operation_id=operation,
                                       request_sha256=request_hash, result=result))
            session.commit()
            return result

    def generate_rolls_http(self, principal, value, catalog):
        from .creation_rolls import AbilityRoll
        operation = Mutation(expected_version=1, operation_id=value.operation_id).operation()
        actor = self._actor(principal, 'characters:write')
        request_hash = self._digest({'kind': 'ability_rolls', 'catalog': catalog['data']['sha256'], **value.model_dump()})
        with Session(self.engine) as session:
            previous = session.exec(select(CreationReceipt).where(CreationReceipt.actor_sub == actor,
                                                                  CreationReceipt.operation_id == operation)).first()
            if previous:
                if previous.request_sha256 != request_hash:
                    raise VersionConflict('Conflicting operation')
                return deepcopy(previous.result)
            rule = catalog['data']['mechanics']['rules']['creation']['abilities']['rolled']
            dice = [[secrets.randbelow(rule['die_sides']) + 1 for _ in range(rule['dice_per_set'])]
                    for _ in range(rule['sets'])]
            roll_id = secrets.token_urlsafe(32)
            result = {'roll_id': roll_id, 'dice': dice,
                      'scores': [sum(sorted(row, reverse=True)[:rule['keep_highest']]) for row in dice]}
            session.add(AbilityRoll(id=roll_id, owner=actor, mechanics_sha256=catalog['data']['sha256'],
                                    dice=json.dumps(dice), expires=time() + 86400))
            session.add(CreationReceipt(id=str(uuid4()), actor_sub=actor, operation_id=operation,
                                       request_sha256=request_hash, result=result))
            session.commit()
            return result

    def update_choices(self, principal, character_id, value, catalog):
        operation = value.operation()
        request_hash = self._digest({'kind': 'choices', **value.model_dump()})
        with Session(self.engine) as session:
            character = self._owned(session, character_id, principal, 'characters:write')
            text_only(character)
            if character.campaign_ref is not None:
                raise UnsupportedMechanics('campaign_choices')
            adapter = self._adapter(catalog, principal['sub'], character)
            previous = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                          Revision.operation_id == operation)).first()
            if previous:
                if previous.request_sha256 != request_hash or previous.kind != 'choices':
                    raise VersionConflict('Conflicting operation')
                self._revision(previous, character, adapter)
                return deepcopy(previous.snapshot) | {'id': character_id, 'version': previous.version}
            if character.state != {} or character.data.get('steps') != []:
                raise UnsupportedMechanics('choices_after_progression_or_state')
            if character.version != value.expected_version:
                raise VersionConflict('Stale version')
            data, derived = adapter.create(value.choices.model_dump())
            changed = session.execute(update(Character).where(Character.id == character_id,
                                      Character.version == value.expected_version).values(
                                          data=data, derived=derived, version=value.expected_version + 1,
                                          updated_at=datetime.now(timezone.utc)))
            if changed.rowcount != 1:
                raise VersionConflict('Stale version')
            session.refresh(character)
            self._append(session, character, principal['sub'], operation, 'choices', request_hash)
            result = self._payload(character) | {'id': character_id, 'version': character.version}
            session.commit()
            return result

    def declare_rest(self, principal, character_id, value, catalog):
        operation = {'kind': value.kind + '_rest', 'expected_version': value.expected_version,
                     'operation_id': value.operation_id}
        return self.operate(principal, character_id, operation, catalog,
                            server_context=value.server_context(), require_sources=('human_gm', 'agent'))

    def _authorize_target(self, principal, value):
        if self.authorize_creation(principal, value, str(uuid4())) != value.universe_ref:
            raise ValueError('Incompatible campaign universe')

    def authorize_creation(self, principal, value, request_id):
        self.authorize_mutation(principal, request_id)
        if value.campaign_ref is None:
            if value.universe_ref is not None:
                raise ValueError('An universe requires a campaign')
            return None
        return self._current_campaign_target(principal, value.campaign_ref, value.edition_id,
                                             request_id, universe_ref=value.universe_ref)

    def _current_campaign_target(self, principal, campaign_ref, edition_id, request_id, *, universe_ref):
        # Re-read the target and its codex service grant, never trusting the
        # previously resolved universe as evidence of current authority.
        universe = self.access.campaign(principal, campaign_ref, edition_id, request_id,
                                        universe_ref=universe_ref)
        claimed = principal.get('campaigns', {}).get(campaign_ref)
        # campaign() itself performs remote reads after its membership check.
        # Check the human last so an exclusion during those reads is observed.
        if claimed not in ('player', 'gm') or self.access.check(principal, campaign_ref, request_id) != claimed:
            raise LookupError('Not found')
        if universe_ref is not None and universe != universe_ref:
            raise ValueError('Incompatible campaign universe')
        return universe

    def authorize_campaign(self, principal, character_id, request_id):
        self._actor(principal, 'characters:write')
        with Session(self.engine) as session:
            character, actor, source = self._state_owned(session, character_id, principal, 'characters:write')
            if source != 'player' or character.owner_sub != actor:
                raise LookupError('Not found')
            return {'edition_id': character.edition_id, 'universe_ref': character.universe_ref,
                    'campaign_ref': character.campaign_ref, 'adapter_version': character.adapter_version}

    def set_campaign(self, principal, character_id, value, catalog, universe_ref):
        operation = value.operation()
        request_hash = self._digest({'kind': 'campaign', **value.model_dump()})
        with Session(self.engine) as session:
            character, actor, source = self._state_owned(session, character_id, principal, 'characters:write')
            if source != 'player' or character.owner_sub != actor:
                raise LookupError('Not found')
            self._verified(session, character, catalog)
            # The old sheet may be private. Its authorization is insufficient
            # for the target campaign after replay/catalogue work. This gate
            # precedes both the receipt path and the compare-and-swap write.
            self._current_campaign_target(principal, value.campaign_ref, character.edition_id,
                                          str(uuid4()), universe_ref=universe_ref)
            previous = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                          Revision.operation_id == operation)).first()
            if previous:
                receipt = session.get(CampaignReceipt, character_id + '/' + operation)
                if (previous.kind != 'campaign' or previous.actor_sub != actor
                        or previous.request_sha256 != request_hash or receipt is None
                        or receipt.request_sha256 != request_hash
                        or self._digest(receipt.result) != receipt.result_sha256):
                    raise VersionConflict('Conflicting operation')
                return deepcopy(receipt.result)
            if character.campaign_ref is not None:
                raise VersionConflict('Character already attached')
            historical_campaigns = {row.campaign_ref for row in session.exec(
                select(DetachReceipt).where(DetachReceipt.character_id == character_id)).all()}
            # A detached restore leaves the campaign too: one campaign per sheet, still.
            historical_campaigns |= {row.campaign_ref for row in session.exec(
                select(RestoreReceipt).where(RestoreReceipt.character_id == character_id)).all()
                if row.result.get('detached')}
            if historical_campaigns and historical_campaigns != {value.campaign_ref}:
                raise VersionConflict('Character belongs to another campaign history')
            if character.universe_ref not in (None, universe_ref):
                raise ValueError('Incompatible universe')
            if character.version != value.expected_version:
                raise VersionConflict('Stale version')
            previous_universe = character.universe_ref
            changed = session.execute(update(Character).where(
                Character.id == character_id, Character.owner_sub == actor,
                Character.version == value.expected_version, Character.campaign_ref.is_(None)).values(
                    campaign_ref=value.campaign_ref, universe_ref=universe_ref,
                    # Private Media assets are bound to campaign_ref=None and
                    # cannot be read as campaign assets after this transition.
                    portrait_asset=None,
                    version=value.expected_version + 1, updated_at=datetime.now(timezone.utc)))
            if changed.rowcount != 1:
                raise VersionConflict('Stale version')
            session.refresh(character)
            self._append(session, character, actor, operation, 'campaign', request_hash)
            result = self.full(character)
            session.add(CampaignReceipt(id=character_id + '/' + operation, character_id=character_id,
                version=character.version, actor_sub=actor, campaign_ref=value.campaign_ref,
                universe_ref=universe_ref, previous_universe_ref=previous_universe,
                request_sha256=request_hash, result=result, result_sha256=self._digest(result)))
            session.commit()
            return result

    def detach_campaign(self, principal, character_id, value, catalog, request_id):
        """Return a sheet to private scope only after Hub proves it is unused."""
        operation = value.operation()
        request_hash = self._digest({'kind': 'detach_campaign', **value.model_dump()})
        with Session(self.engine) as session:
            character, actor, source = self._state_owned(session, character_id, principal, 'characters:write')
            if source != 'player' or character.owner_sub != actor:
                raise LookupError('Not found')
            prior = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                      Revision.operation_id == operation)).first()
            receipt = session.get(DetachReceipt, character_id + '/' + operation) if prior else None
            campaign_ref = character.campaign_ref if character.campaign_ref else receipt.campaign_ref if receipt else None
            if campaign_ref is None:
                raise VersionConflict('Character is not attached', 'character_not_attached')

            def guard():
                claimed = principal.get('campaigns', {}).get(campaign_ref)
                if claimed not in ('player', 'gm') or self.access.check(principal, campaign_ref, request_id) != claimed:
                    raise LookupError('Not found')
                if self.access.character_engagement(campaign_ref, character_id, request_id):
                    raise VersionConflict('Character engaged in a session', 'character_engaged')
                if self.access.character_assigned(campaign_ref, character_id, request_id):
                    raise VersionConflict('Character assigned in Hub', 'character_assigned')

            guard()
            self._verified(session, character, catalog)
            if prior:
                if (prior.kind != 'detach_campaign' or prior.actor_sub != actor
                        or prior.request_sha256 != request_hash or receipt is None
                        or receipt.actor_sub != actor or receipt.version != prior.version
                        or receipt.request_sha256 != request_hash
                        or self._digest(receipt.result) != receipt.result_sha256):
                    raise VersionConflict('Conflicting operation', 'operation_conflict')
                guard()
                return deepcopy(receipt.result)
            if character.version != value.expected_version:
                raise VersionConflict('Stale version')
            # A private sheet has no universe. Codex and marked instances stay
            # campaign-scoped; ordinary rules inventory may remain with its
            # owner, but a detached sheet cannot enter a different campaign.
            state = character.state or {}
            if any(item.get('ref', '').startswith('codex:') or item.get('instance_id')
                   for item in state.get('inventory', [])) or any(
                       ability.get('source') == 'codex' for ability in state.get('abilities', [])):
                raise VersionConflict('Campaign assets must be removed first', 'character_has_assets')
            guard()
            changed = session.execute(update(Character).where(
                Character.id == character_id, Character.owner_sub == actor,
                Character.version == value.expected_version,
                Character.campaign_ref == campaign_ref).values(
                    campaign_ref=None, universe_ref=None, portrait_asset=None,
                    version=value.expected_version + 1,
                    updated_at=datetime.now(timezone.utc)))
            if changed.rowcount != 1:
                raise VersionConflict('Stale version')
            session.refresh(character)
            self._append(session, character, actor, operation, 'detach_campaign', request_hash)
            result = self.full(character)
            session.add(DetachReceipt(id=character_id + '/' + operation,
                character_id=character_id, campaign_ref=campaign_ref, actor_sub=actor,
                version=character.version, request_sha256=request_hash,
                result=result, result_sha256=self._digest(result)))
            session.commit()
            return result

    def archive(self, principal, character_id, value, catalog, request_id):
        """Hide a sheet while preserving immutable history and transfer replay."""
        operation = value.operation()
        request_hash = self._digest({'kind': 'archive', **value.model_dump()})
        require_scope(principal, 'characters:write')
        if principal.get('token_use') != 'user' or not principal.get('sub', '').startswith('user/'):
            raise PermissionError('Forbidden')
        actor = principal['sub']
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            if character is None or character.owner_sub != actor:
                raise LookupError('Not found')
            if self.access.check(principal, None, request_id) != 'active':
                raise PermissionError('Forbidden')
            campaign_ref = character.campaign_ref
            if campaign_ref:
                claimed = principal.get('campaigns', {}).get(campaign_ref)
                if claimed not in ('gm', 'player') or self.access.check(principal, campaign_ref, request_id) != claimed:
                    raise LookupError('Not found')

            def guard():
                if campaign_ref:
                    if self.access.character_engagement(campaign_ref, character_id, request_id):
                        raise VersionConflict('Character engaged in a session', 'character_engaged')
                    if self.access.character_assigned(campaign_ref, character_id, request_id):
                        raise VersionConflict('Character assigned in Hub', 'character_assigned')

            guard()
            self._verified(session, character, catalog)
            prior = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                      Revision.operation_id == operation)).first()
            receipt = session.get(ArchiveReceipt, character_id + '/' + operation) if prior else None
            if prior:
                if (prior.kind != 'archive' or prior.actor_sub != actor
                        or prior.request_sha256 != request_hash or receipt is None
                        or receipt.actor_sub != actor or receipt.version != prior.version
                        or receipt.request_sha256 != request_hash
                        or self._digest(receipt.result) != receipt.result_sha256):
                    raise VersionConflict('Conflicting operation', 'operation_conflict')
                guard()
                return deepcopy(receipt.result)
            if character.archived_at is not None:
                raise LookupError('Not found')
            if character.version != value.expected_version:
                raise VersionConflict('Stale version')
            state = character.state or {}
            if any(item.get('instance_id') or item.get('ref', '').startswith('codex:')
                   for item in state.get('inventory', [])) or any(
                       ability.get('source') == 'codex' for ability in state.get('abilities', [])):
                # Archive must remain reversible if the campaign later disappears.
                # These campaign-bound assets cannot follow the detached restore.
                raise VersionConflict('Campaign assets must be removed before archive', 'character_has_assets')
            guard()
            archived_at = datetime.now(timezone.utc)
            changed = session.execute(update(Character).where(
                Character.id == character_id, Character.owner_sub == actor,
                Character.version == value.expected_version,
                Character.archived_at.is_(None)).values(
                    archived_at=archived_at, version=value.expected_version + 1,
                    updated_at=archived_at))
            if changed.rowcount != 1:
                raise VersionConflict('Stale version')
            session.refresh(character)
            self._append(session, character, actor, operation, 'archive', request_hash)
            result = {'id': character_id, 'archived': True, 'version': character.version}
            session.add(ArchiveReceipt(id=character_id + '/' + operation,
                character_id=character_id, actor_sub=actor, campaign_ref=campaign_ref,
                version=character.version, request_sha256=request_hash,
                result=result, result_sha256=self._digest(result)))
            session.commit()
            return result

    def restore(self, principal, character_id, value, catalog, request_id):
        """Undo an archive. Owner only; a campaign sheet is revalidated fail closed.

        The sheet stays attached to the campaign it had when archived. Restoring
        it is refused (409, or 503 if Hub/Codex are unavailable) unless Hub still
        has that campaign, the owner is still a current member, and the sheet is
        neither engaged in a session nor assigned to a member.

        Dead end removal: with ``detach_if_campaign_invalid`` the owner may accept
        a detached restore when Hub *explicitly* says the campaign cannot be used
        again (owner not a member, campaign gone, edition/universe changed). The
        sheet then leaves the campaign exactly as ``detach_campaign`` does, in the
        same transaction (one version, one revision). An unreachable or malformed
        Hub/Codex answer is never such a proof (503)."""
        operation = value.operation()
        opt_in = value.detach_if_campaign_invalid
        payload = value.model_dump()
        if not opt_in:  # keeps the hash of receipts written before the option existed
            payload.pop('detach_if_campaign_invalid')
        request_hash = self._digest({'kind': 'restore', **payload})
        require_scope(principal, 'characters:write')
        if principal.get('token_use') != 'user' or not principal.get('sub', '').startswith('user/'):
            raise PermissionError('Forbidden')
        actor = principal['sub']
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            if character is None or character.owner_sub != actor:
                raise LookupError('Not found')
            if self.access.check(principal, None, request_id) != 'active':
                raise PermissionError('Forbidden')
            prior = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                      Revision.operation_id == operation)).first()
            receipt = session.get(RestoreReceipt, character_id + '/' + operation) if prior else None
            campaign_ref = character.campaign_ref
            if prior and receipt is not None:
                campaign_ref = receipt.campaign_ref

            def guard():
                """None when the campaign is usable; a reason when Hub proved it is not."""
                if not campaign_ref:
                    return None
                # Hub's fresh, explicit answer first. Unreachable -> DependencyUnavailable (503).
                role = self.access.check(principal, campaign_ref, request_id)
                reason = None
                if role is None:
                    reason = 'owner_not_member'
                else:
                    # A sheet must never come back referencing a campaign its owner left.
                    if principal.get('campaigns', {}).get(campaign_ref) != role:
                        raise VersionConflict('Campaign claim outdated; detach is impossible while archived', 'campaign_invalid')
                    try:
                        self.access.campaign(principal, campaign_ref, character.edition_id, request_id,
                                             universe_ref=character.universe_ref)
                    except LookupError:
                        # Membership changed under us: not an explicit proof of anything.
                        raise VersionConflict('Campaign membership changed', 'campaign_invalid') from None
                    except CampaignIncompatible:
                        # Only well-formed Hub/Codex bodies whose edition/universe differ.
                        reason = 'campaign_incompatible'
                    except ValueError:
                        # Any other ValueError is ambiguous: fail closed, never a detach.
                        raise DependencyUnavailable() from None
                try:
                    engaged = self.access.character_engagement(campaign_ref, character_id, request_id)
                    assigned = self.access.character_assigned(campaign_ref, character_id, request_id)
                except DependencyNotFound:
                    # Hub's identity check proved this service is allocated the
                    # campaign, so a 404 on its resources means it is gone: nothing
                    # can be engaged or assigned there. Only valid with that proof.
                    if reason != 'owner_not_member':
                        raise
                    return 'campaign_absent'
                if engaged:
                    raise VersionConflict('Character engaged in a session', 'character_engaged')
                if assigned:
                    raise VersionConflict('Character assigned in Hub', 'character_assigned')
                return reason

            self._verified(session, character, catalog)
            if prior:
                if (prior.kind != 'restore' or prior.actor_sub != actor
                        or prior.request_sha256 != request_hash or receipt is None
                        or receipt.actor_sub != actor or receipt.version != prior.version
                        or receipt.request_sha256 != request_hash
                        or self._digest(receipt.result) != receipt.result_sha256):
                    raise VersionConflict('Conflicting operation', 'operation_conflict')
                # A detached restore left the campaign for good: nothing to revalidate.
                if not receipt.result.get('detached') and guard() is not None:
                    raise VersionConflict('Campaign no longer valid', 'campaign_invalid')
                return deepcopy(receipt.result)
            if character.archived_at is None:
                raise VersionConflict('Character is not archived', 'character_not_archived')
            if character.version != value.expected_version:
                raise VersionConflict('Stale version')
            invalid = guard()
            values = {}
            extra = {}
            if invalid is not None:
                if not opt_in:
                    raise VersionConflict('Campaign no longer valid; restore needs detach_if_campaign_invalid', 'campaign_invalid')
                # Same rule as detach_campaign: campaign assets cannot follow a private sheet.
                state = character.state or {}
                if any(item.get('ref', '').startswith('codex:') or item.get('instance_id')
                       for item in state.get('inventory', [])) or any(
                           ability.get('source') == 'codex' for ability in state.get('abilities', [])):
                    raise VersionConflict('Campaign assets must be removed first', 'character_has_assets')
                values = {'campaign_ref': None, 'universe_ref': None, 'portrait_asset': None}
                extra = {'detached': True, 'previous_campaign_ref': campaign_ref,
                         'previous_universe_ref': character.universe_ref, 'detach_reason': invalid}
            changed = session.execute(update(Character).where(
                Character.id == character_id, Character.owner_sub == actor,
                Character.version == value.expected_version,
                Character.campaign_ref == character.campaign_ref if character.campaign_ref
                else Character.campaign_ref.is_(None),
                Character.archived_at.is_not(None)).values(
                    archived_at=None, version=value.expected_version + 1,
                    updated_at=datetime.now(timezone.utc), **values))
            if changed.rowcount != 1:
                raise VersionConflict('Stale version')
            session.refresh(character)
            self._append(session, character, actor, operation, 'restore', request_hash)
            result = self.full(character) | extra
            session.add(RestoreReceipt(id=character_id + '/' + operation,
                character_id=character_id, actor_sub=actor, campaign_ref=campaign_ref,
                version=character.version, request_sha256=request_hash,
                result=result, result_sha256=self._digest(result)))
            session.commit()
            return result

    def _continuation_source(self, session, principal, character_id, request_id):
        # The sheet stays its owner's property: no membership in its former campaign is required.
        actor = self._actor(principal, 'characters:write')
        character = session.get(Character, character_id)
        if character is None or character.archived_at is not None or character.owner_sub != actor:
            raise LookupError('Not found')
        if self.access.check(principal, None, request_id) != 'active':
            raise PermissionError('Forbidden')
        return character, actor

    @staticmethod
    def _lineage(session, character):
        """The root sheet and every continuation of it (all share the owner), archived ones included."""
        rows = {row.id: row for row in session.exec(select(Character).where(Character.owner_sub == character.owner_sub))}

        def root(row):
            seen = set()
            while row.continued_from and row.id not in seen:
                seen.add(row.id)
                parent = rows.get(row.continued_from.removeprefix('characters:'))
                if parent is None:
                    break
                row = parent
            return row.id
        origin = root(character)
        return [row for row in rows.values() if root(row) == origin]

    def continuation_context(self, principal, character_id, request_id):
        with Session(self.engine) as session:
            return self._continuation_source(session, principal, character_id, request_id)[0].adapter_version

    def _continuation_history(self, character, catalog):
        """Revisions of the new sheet: its creation, then each level step, all revalidated."""
        if sheet_mode(character) == 'text' or module_sheet(character):
            self._verified(None, character, catalog)
            return [('creation', deepcopy(character.data), deepcopy(character.derived))]
        adapter = self._adapter(catalog, character.owner_sub, character)
        chain = adapter.history(character.data)
        if chain[-1][1] != character.derived:
            raise ValueError('Invalid derived state')
        return [('creation' if index == 0 else 'level_up', data, derived) for index, (data, derived) in enumerate(chain)]

    def continue_character(self, principal, character_id, value, catalog, request_id):
        """New sheet, same owner, mechanics and progression, fresh (uninitialized) state, target campaign.

        The source keeps its single campaign history; it is never changed here."""
        operation = value.operation()
        request_hash = self._digest({'kind': 'continuation', 'source': character_id, **value.model_dump()})
        with Session(self.engine) as session:
            source, actor = self._continuation_source(session, principal, character_id, request_id)
            if value.campaign_ref == source.campaign_ref:
                raise VersionConflict('Character already in this campaign', 'same_campaign')
            universe = self._current_campaign_target(principal, value.campaign_ref, source.edition_id,
                                                     request_id, universe_ref=source.universe_ref)
            prior = session.exec(select(ContinuationReceipt).where(ContinuationReceipt.actor_sub == actor,
                                 ContinuationReceipt.operation_id == operation)).first()
            if prior is not None:
                if (prior.request_sha256 != request_hash or prior.source_id != character_id
                        or self._digest(prior.result) != prior.result_sha256):
                    raise VersionConflict('Conflicting operation', 'operation_conflict')
                # The stored result stays the answer, even once that copy is archived.
                if session.get(Character, prior.character_id) is None:
                    raise LookupError('Not found')
                return deepcopy(prior.result)
            if any(row.campaign_ref == value.campaign_ref and row.archived_at is None
                   for row in self._lineage(session, source)):
                raise VersionConflict('Character already continued in this campaign', 'continuation_exists')
            if source.version != value.expected_version:
                raise VersionConflict('Stale version')
            revisions = self._continuation_history(source, catalog)
            versions = {key: getattr(source, key) for key in ('edition_id', 'adapter_version', 'mechanics_sha256')}
            character = Character(id='character/' + str(uuid4()), owner_sub=actor, campaign_ref=value.campaign_ref,
                                  universe_ref=universe, name=source.name, description=source.description,
                                  description_public=source.description_public, portrait_asset=None,
                                  continued_from='characters:' + source.id, data=deepcopy(revisions[-1][1]),
                                  derived=deepcopy(revisions[-1][2]), state={}, version=len(revisions), **versions)
            session.add(character)
            for version, (kind, data, derived) in enumerate(revisions, 1):
                payload = {'data': deepcopy(data), 'derived': deepcopy(derived), 'state': {}, **versions}
                session.add(Revision(id='character-event/' + str(uuid4()), character_id=character.id, version=version,
                                     actor_sub=actor, kind=kind, request_sha256=request_hash, snapshot=payload,
                                     snapshot_sha256=self._digest(payload),
                                     operation_id=operation if version == 1 else str(uuid5(UUID(operation), str(version)))))
            # Catalogue replay may be long: target authority is re-read at the write boundary.
            self._current_campaign_target(principal, value.campaign_ref, source.edition_id,
                                          request_id, universe_ref=source.universe_ref)
            result = self.full(character)
            session.add(ContinuationReceipt(id=character.id, source_id=character_id,
                        character_id=character.id, campaign_ref=value.campaign_ref, actor_sub=actor,
                        operation_id=operation, request_sha256=request_hash, result=result,
                        result_sha256=self._digest(result)))
            session.commit()
            return result

    def archive_context(self, principal, character_id):
        require_scope(principal, 'characters:write')
        if principal.get('token_use') != 'user':
            raise PermissionError('Forbidden')
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            if character is None or character.owner_sub != principal.get('sub'):
                raise LookupError('Not found')
            return character.adapter_version
