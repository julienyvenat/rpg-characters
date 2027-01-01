"""Private state operations, audited in the same transaction as sheet revisions.

Facades must refresh identity before every call. Campaign and service writes
remain refused until ticket07 supplies trusted membership authorization.
"""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import UUID, uuid4
import secrets

from pydantic import Field, ValidationError
from sqlalchemy import Column, JSON, UniqueConstraint, update
from sqlmodel import SQLModel, Field as SQLField, Session, select

from .character import Character, UnsupportedMechanics, text_only
from .creation import CreationValidationError
from .game_state import Operation, StateAdapter, GameAbility
from .history import Revision, VersionConflict, Rollback, Mutation
from .progression_history import ProgressionHistory, LevelUp
from .progression_adapter import ProgressionAdapter
from .mechanics import GAME_VERSION, PROGRESSION_VERSION
from .rules import RulesError
from .game_rules import validate_rest

# Table effects a revert may cross, plus metadata edits that keep the same state; everything else (rests, inventory,
# progression) keeps its own receipts.
REVERTIBLE = {'state:' + kind for kind in ('damage', 'heal', 'temporary_hp', 'spend_slot', 'spend_resource',
                                           'add_condition', 'remove_condition', 'exhaustion', 'consume_item',
                                           'use_ability', 'revert_state')} | {'metadata', 'portrait'}


class StateEvent(SQLModel, table=True):
    __table_args__ = (UniqueConstraint('character_id', 'version'),
                      UniqueConstraint('character_id', 'operation_id'))
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(foreign_key='character.id', index=True)
    version: int
    actor_sub: str
    actor_source: str
    operation_id: str
    kind: str
    request: dict = SQLField(sa_column=Column(JSON, nullable=False))
    created_at: datetime = SQLField(default_factory=lambda: datetime.now(timezone.utc))


class StateEvidence(SQLModel, table=True):
    __table_args__ = (UniqueConstraint('character_id', 'operation_id'),
                      UniqueConstraint('character_id', 'version'))
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(foreign_key='character.id', index=True)
    operation_id: str
    version: int
    payload: dict = SQLField(sa_column=Column(JSON, nullable=False))
    checksum: str


class CompletedRest(SQLModel, table=True):
    __table_args__ = (UniqueConstraint('character_id', 'rest_id'),)
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(foreign_key='character.id', index=True)
    rest_id: str
    operation_id: str
    version: int
    kind: str
    started_at: float
    ended_at: float



class ResourceTurn(SQLModel, table=True):
    __table_args__ = (UniqueConstraint('character_id', 'resource_ref', 'turn_ref'),)
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(foreign_key='character.id', index=True)
    resource_ref: str
    turn_ref: str
    operation_id: str
    version: int


class AbilityAudit(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(index=True)
    operation_id: str
    version: int
    request_id: str
    service: str | None = None
    reason: str | None = None


class ItemAudit(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(index=True)
    operation_id: str
    version: int
    request_id: str
    service: str | None = None
    reason: str | None = None


class ItemInstance(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    campaign_ref: str = SQLField(index=True)
    ref: str
    binding: str
    holder_id: str | None
    retired: bool = False


class QuestGiftApproval(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    source_id: str
    recipient_id: str
    campaign_ref: str
    operation_id: str
    request_sha256: str
    approver_sub: str



class CancelLevelUp(Mutation):
    reason: str | None = Field(default=None, max_length=500)


class LevelUpCancellation(SQLModel, table=True):
    """Trace d'une montée de niveau annulée par le MJ humain (CDC XP, XP-12) : qui, pourquoi, quelle montée."""
    id: str = SQLField(primary_key=True)  # character_id/operation_id
    character_id: str = SQLField(index=True)
    operation_id: str
    version: int
    cancelled_version: int
    actor_sub: str
    request_id: str
    reason: str | None = None
    hit_points_roll: int | None = None  # dé de vie de la montée annulée, repris quand elle est refaite
    created_at: datetime = SQLField(default_factory=lambda: datetime.now(timezone.utc))


class StateHistory(ProgressionHistory):
    def __init__(self, engine, *, state_authorizer=None):
        if state_authorizer is not None and not callable(state_authorizer):
            raise ValueError('Invalid state authorization provider')
        self.state_authorizer = state_authorizer
        super().__init__(engine)
        SQLModel.metadata.create_all(engine, tables=[StateEvent.__table__, StateEvidence.__table__, CompletedRest.__table__, ResourceTurn.__table__, AbilityAudit.__table__, ItemAudit.__table__, ItemInstance.__table__, QuestGiftApproval.__table__, LevelUpCancellation.__table__])

    def _adapter(self, catalog, owner, character=None):
        if character is not None:
            text_only(character)
        version = catalog.get('data', {}).get('version')
        if version not in (PROGRESSION_VERSION, GAME_VERSION):
            raise RulesError('unsupported_mechanics')
        adapter = ProgressionAdapter(catalog, rolls=self.rolls, owner=owner, version=version)
        if character is not None and (character.adapter_version != version
                                      or character.edition_id != adapter.catalog['edition_id']
                                      or character.mechanics_sha256 != adapter.catalog['sha256']):
            raise UnsupportedMechanics('revision_migration')
        return adapter

    def _campaign_owner(self, principal, character, scope):
        # Mechanical changes on a campaign sheet stay with its human owner, whose
        # current membership the provider re-checks; GM/service sources never edit it.
        if self.state_authorizer is None:
            return super()._campaign_owner(principal, character, scope)
        if self.state_authorizer(principal, character, scope) != 'player':
            raise LookupError('Not found')

    def _state_owned(self, session, character_id, principal, scope):
        if self.state_authorizer is None:
            character = self._owned(session, character_id, principal, scope)
            return character, principal['sub'], 'player'
        if (not isinstance(principal, dict) or scope not in principal.get('scope', [])
                or principal.get('token_use') not in ('user', 'service')
                or not isinstance(principal.get('sub'), str)):
            raise PermissionError('Forbidden')
        actor = principal['sub']
        prefix = 'user/' if principal['token_use'] == 'user' else 'service/'
        if not actor.startswith(prefix):
            raise PermissionError('Forbidden')
        character = session.get(Character, character_id)
        if character is None or character.archived_at is not None:
            raise LookupError('Not found')
        # The provider refreshes account/membership and returns a server-derived
        # source. It is a callable dependency, never a body/JWT claim override.
        source = self.state_authorizer(principal, character, scope)
        if source == 'player':
            if principal['token_use'] != 'user' or character.owner_sub != actor:
                raise LookupError('Not found')
        elif source in ('human_gm', 'agent'):
            use = 'user' if source == 'human_gm' else 'service'
            if principal['token_use'] != use or character.campaign_ref is None or scope == 'characters:write':
                raise PermissionError('Forbidden')
        else:
            raise LookupError('Not found')
        return character, actor, source

    def _trusted(self, character, catalog):
        adapter = self._adapter(catalog, character.owner_sub, character)
        data, derived = adapter.rebuild(character.data)
        if derived != character.derived:
            raise ValueError('Invalid derived state')
        return StateAdapter(adapter, data, derived)

    def get_state(self, principal, character_id, catalog):
        with Session(self.engine) as session:
            character, _, _ = self._state_owned(session, character_id, principal, 'characters:read')
            adapter = self._trusted(character, catalog)
            self._replay(session, character, adapter)
            return self._payload(character) | {'id': character.id, 'version': character.version}

    @staticmethod
    def _apply_state(adapter, state, request, evidence):
        return adapter.apply(state, request) if evidence is None else adapter.apply(state, request, evidence=evidence)

    def _check_rest(self, session, character, evidence, kind, version):
        trusted = evidence['trusted']
        records = session.exec(select(CompletedRest).where(CompletedRest.character_id == character.id,
                                                          CompletedRest.version < version)).all()
        if any(row.rest_id == evidence['rest_id'] or
               (trusted['started_at'] < row.ended_at and trusted['ended_at'] > row.started_at) for row in records):
            raise ValueError('Rest already used or overlapping')
        previous = max((row.ended_at for row in records if row.kind == 'long_rest'), default=None)
        if trusted['previous_long_rest_end'] != previous or trusted['already_completed'] is not False:
            raise ValueError('Invalid rest chronology')

    @staticmethod
    def _check_revert(session, character_id, target, version):
        """A revert only crosses table effects (« Annuler le dernier tour », GF-14), never a rest, progression or
        inventory receipt, and lands on an initialised state strictly in the past."""
        kinds = session.exec(select(Revision.kind).where(Revision.character_id == character_id,
                                                        Revision.version >= target, Revision.version < version)
                             .order_by(Revision.version)).all()
        if not 1 <= target < version - 1 or kinds[0] == 'creation' or any(kind not in REVERTIBLE for kind in kinds[1:]):
            raise ValueError('State revert out of reach')

    def _check_hit_die(self, session, character, request, version):
        rest = session.exec(select(CompletedRest).where(CompletedRest.character_id == character.id,
                                                       CompletedRest.operation_id == request.rest_operation_id,
                                                       CompletedRest.version < version)).first()
        if rest is None or rest.kind != 'short_rest':
            raise ValueError('Completed short rest required')
        later = session.exec(select(Revision).where(Revision.character_id == character.id,
                                                    Revision.version > rest.version,
                                                    Revision.version < version)).all()
        if any(row.kind != 'state:spend_hit_die' for row in later):
            raise ValueError('Hit dice spending phase ended')

    def _resource_evidence(self, session, character, request, adapter, server_context):
        rule = adapter.game['resources'].get(request.ref)
        if rule is None or not set(rule['preconditions']) - {'not_heavy_armor'}:
            if server_context is not None:
                raise ValueError('Unexpected resource context')
            return None
        if server_context is None:
            return None
        if not isinstance(server_context, dict) or set(server_context) != {'turn_ref', 'action_type', 'spell_ref'}:
            raise ValueError('Invalid resource context')
        turn = server_context['turn_ref']
        if turn is not None and (not isinstance(turn, str) or not turn.startswith('turn/')
                                 or str(UUID(turn[5:])) != turn[5:]):
            raise ValueError('Invalid turn context')
        if server_context['action_type'] not in (None, 'magic', 'other'):
            raise ValueError('Invalid action context')
        spell = server_context['spell_ref']
        if spell is not None and (not isinstance(spell, str) or adapter.entities.get(spell, {}).get('type') != 'spell'):
            raise ValueError('Invalid spell context')
        if 'once_per_turn' in rule['preconditions']:
            if turn is None:
                raise UnsupportedMechanics('resource_turn_context')
            used = session.exec(select(ResourceTurn).where(ResourceTurn.character_id == character.id,
                                                            ResourceTurn.resource_ref == request.ref,
                                                            ResourceTurn.turn_ref == turn,
                                                            ResourceTurn.version <= character.version)).first()
            if used is not None:
                raise ValueError('Resource already used this turn')
        payload = {'resource_context': deepcopy(server_context)}
        self._digest(payload)
        return payload

    def _evidence_for(self, session, character, request, adapter, server_context):
        if request.kind == 'grant_item' and request.ref.startswith('codex:item/'):
            if not isinstance(server_context, dict) or set(server_context) != {'codex_item'}:
                raise ValueError('Trusted codex item source required')
            from .game_state import CodexItemSnapshot
            snapshot = CodexItemSnapshot.model_validate(server_context['codex_item']).model_dump()
            if snapshot['id'] != request.ref.removeprefix('codex:'):
                raise ValueError('Wrong codex item source')
            return {'codex_item': snapshot}
        if request.kind == 'remove_ability':
            if (not isinstance(server_context, dict) or set(server_context) != {'approval'}
                    or not isinstance(server_context['approval'], dict)
                    or set(server_context['approval']) != {'owner', 'players', 'voters'}):
                raise ValueError('Ability removal approval required')
            self._digest(server_context)
            return deepcopy(server_context)
        if request.kind == 'grant_ability':
            if not isinstance(server_context, dict) or set(server_context) != {'ability'}:
                raise ValueError('Trusted ability source required')
            ability = GameAbility.model_validate(server_context['ability']).model_dump()
            if ability['ref'] != request.ref:
                raise ValueError('Wrong ability source')
            return {'ability': ability}
        if adapter.game is None:
            return None
        if request.kind == 'spend_resource':
            return self._resource_evidence(session, character, request, adapter, server_context)
        if request.kind == 'spend_hit_die':
            self._check_hit_die(session, character, request, character.version + 1)
            if str(request.die) not in adapter.derived['hit_dice']:
                raise ValueError('Unavailable hit die pool')
            return {'server_roll': secrets.randbelow(request.die) + 1,
                    'rest_operation_id': request.rest_operation_id}
        if request.kind not in ('short_rest', 'long_rest'):
            if server_context is not None:
                raise ValueError('Unexpected server context')
            return None
        # This argument is never a DTO/body field. Only a trusted game-time
        # provider may assemble it; HTTP/MCP cannot forward player evidence.
        keys = {'rest_id', 'started_at', 'ended_at', 'initial_hp', 'sleep_seconds',
                'light_activity_seconds', 'interruptions', 'resumed'}
        if not isinstance(server_context, dict) or set(server_context) != keys:
            raise UnsupportedMechanics('trusted_rest_context_required')
        rest_id = server_context['rest_id']
        if not isinstance(rest_id, str) or str(UUID(rest_id)) != rest_id:
            raise ValueError('Invalid server rest identifier')
        previous = session.exec(select(CompletedRest).where(CompletedRest.character_id == character.id,
                                                           CompletedRest.version <= character.version,
                                                           CompletedRest.kind == 'long_rest')).all()
        trusted = {key: deepcopy(value) for key, value in server_context.items() if key != 'rest_id'}
        trusted.update(previous_long_rest_end=max((row.ended_at for row in previous), default=None),
                       already_completed=False)
        evidence = {'rest_id': rest_id, 'trusted': trusted}
        validate_rest(adapter.catalog, 'short' if request.kind == 'short_rest' else 'long', trusted)
        self._digest(evidence)
        self._check_rest(session, character, evidence, request.kind, character.version + 1)
        return evidence

    def _replay(self, session, character, adapter, *, through=None):
        """Validate an immutable revision prefix, including live-state migrations."""
        limit = character.version if through is None else min(through, character.version)
        rows = session.exec(select(Revision).where(Revision.character_id == character.id,
                                                  Revision.version <= limit)
                            .order_by(Revision.version)).all()
        events = {event.version: event for event in session.exec(select(StateEvent).where(
            StateEvent.character_id == character.id, StateEvent.version <= limit)).all()}
        validated, cache = {}, {}
        kinds = {row.version: row.kind for row in rows}
        previous = None
        previous_adapter = None
        for row in rows:
            source = row.snapshot
            if (row.version != len(validated) + 1 or self._digest(source) != row.snapshot_sha256
                    or set(source) != set(self._payload(character))
                    or any(source[key] != getattr(character, key) for key in
                           ('edition_id', 'adapter_version', 'mechanics_sha256'))
                    or (not row.kind.startswith('state:') and row.kind != 'level_up_cancel'
                        and row.actor_sub != character.owner_sub)):
                raise ValueError('Invalid state revision')
            key = self._digest(source['data'])
            if key not in cache:
                cache[key] = adapter.adapter.rebuild(source['data'])
            data, derived = cache[key]
            if derived != source['derived']:
                raise ValueError('Invalid derived revision')
            current_adapter = StateAdapter(adapter.adapter, data, derived)
            if previous is None:
                if row.kind != 'creation' or data['steps'] or source['state'] != {}:
                    raise ValueError('Invalid initial revision')
                state = {}
            elif row.kind.startswith('state:'):
                event = events.pop(row.version, None)
                if event is None:
                    raise ValueError('Missing state event')
                request = Operation.validate_python(event.request)
                if request.kind in ('grant_ability', 'use_ability', 'remove_ability', 'restore_ability'):
                    audit = session.get(AbilityAudit, character.id + '/' + row.operation_id)
                    if (audit is None or audit.version != row.version or audit.character_id != character.id
                            or audit.operation_id != row.operation_id or not audit.request_id
                            or audit.reason != request.reason
                            or audit.service != (event.actor_sub if event.actor_source == 'agent' else None)):
                        raise ValueError('Invalid ability audit')
                if request.kind in ('grant_item', 'confiscate_item', 'gift_out', 'gift_in', 'force_out', 'force_in'):
                    audit = session.get(ItemAudit, character.id + '/' + row.operation_id)
                    if (audit is None or audit.version != row.version or audit.character_id != character.id
                            or audit.operation_id != row.operation_id or not audit.request_id
                            or audit.reason != request.reason
                            or audit.service != (event.actor_sub if event.actor_source == 'agent' else None)):
                        raise ValueError('Invalid item audit')
                if (request.operation() != row.operation_id or event.operation_id != row.operation_id
                        or event.kind != request.kind or row.kind != 'state:' + request.kind
                        or event.actor_sub != row.actor_sub
                        or (event.actor_source == 'player' and event.actor_sub != character.owner_sub
                            and request.kind != 'gift_in')
                        or (event.actor_source == 'human_gm' and not event.actor_sub.startswith('user/'))
                        or (event.actor_source == 'agent' and not event.actor_sub.startswith('service/'))
                        or event.actor_source not in ('player', 'human_gm', 'agent')
                        or request.expected_version + 1 != row.version
                        or row.request_sha256 != self._digest(event.request)
                        or data != previous['data'] or derived != previous['derived']):
                    raise ValueError('Invalid state journal')
                if request.kind in ('gift_out', 'gift_in', 'force_out', 'force_in'):
                    counterpart = session.exec(select(StateEvent).where(
                        StateEvent.character_id == request.peer_character,
                        StateEvent.operation_id == row.operation_id)).first()
                    peer = session.get(Character, request.peer_character)
                    opposite = request.kind.rsplit('_', 1)[0] + ('_in' if request.kind.endswith('_out') else '_out')
                    peer_revision = session.exec(select(Revision).where(
                        Revision.character_id == request.peer_character,
                        Revision.version == counterpart.version)).first() if counterpart else None
                    if (counterpart is None or counterpart.kind != opposite
                            or peer is None or peer_revision is None
                            or (request.kind.startswith('gift_') and event.actor_sub !=
                                (character.owner_sub if request.kind == 'gift_out' else peer.owner_sub))
                            or peer_revision.kind != 'state:' + counterpart.kind
                            or peer_revision.request_sha256 != self._digest(counterpart.request)
                            or peer_revision.snapshot_sha256 != self._digest(peer_revision.snapshot)
                            or peer_revision.operation_id != row.operation_id
                            or counterpart.actor_sub != event.actor_sub
                            or counterpart.request.get('peer_character') != character.id
                            or any(counterpart.request.get(key) != event.request.get(key)
                                   for key in ('ref', 'quantity', 'binding', 'instance_id', 'codex_item',
                                               'reason', 'reverses_operation_id', 'approval_sha256'))):
                        raise ValueError('Invalid transfer counterpart')
                    if request.kind.startswith('gift_') and request.binding == 'quest':
                        source_id = character.id if request.kind == 'gift_out' else request.peer_character
                        approval = session.get(QuestGiftApproval, source_id + '/' + row.operation_id)
                        registered = session.get(ItemInstance, request.instance_id)
                        if (approval is None or approval.request_sha256 != request.approval_sha256
                                or approval.recipient_id != (request.peer_character if request.kind == 'gift_out' else character.id)
                                or registered is None or registered.binding != 'quest'
                                or registered.ref != request.ref
                                or approval.campaign_ref != registered.campaign_ref
                                or not approval.approver_sub.startswith('user/')):
                            raise ValueError('Missing quest gift approval')
                if previous['state'] == {}:
                    if request.kind != 'initialize':
                        raise ValueError('State initialization missing')
                    state = current_adapter.initial(wear_armor=request.wear_armor)
                elif request.kind == 'initialize':
                    raise ValueError('State already initialized')
                else:
                    stored = session.exec(select(StateEvidence).where(StateEvidence.character_id == character.id,
                                                                     StateEvidence.version == row.version)).first()
                    evidence = None
                    if stored is not None:
                        if stored.operation_id != event.operation_id or self._digest(stored.payload) != stored.checksum:
                            raise ValueError('Invalid server evidence')
                        evidence = deepcopy(stored.payload)
                    if request.kind in ('short_rest', 'long_rest'):
                        if evidence is None:
                            raise ValueError('Missing rest evidence')
                        self._check_rest(session, character, evidence, request.kind, row.version)
                        completed = session.exec(select(CompletedRest).where(CompletedRest.character_id == character.id,
                                                                           CompletedRest.version == row.version)).first()
                        if (completed is None or completed.rest_id != evidence['rest_id']
                                or completed.operation_id != row.operation_id or completed.kind != request.kind
                                or completed.started_at != evidence['trusted']['started_at']
                                or completed.ended_at != evidence['trusted']['ended_at']):
                            raise ValueError('Invalid rest receipt')
                    elif request.kind == 'spend_resource' and current_adapter.game:
                        rule = current_adapter.game['resources'].get(request.ref)
                        if rule and 'once_per_turn' in rule['preconditions']:
                            if evidence is None or 'resource_context' not in evidence:
                                raise ValueError('Missing resource context')
                            used = session.exec(select(ResourceTurn).where(ResourceTurn.character_id == character.id,
                                                                          ResourceTurn.version == row.version,
                                                                          ResourceTurn.resource_ref == request.ref)).first()
                            if (used is None or used.turn_ref != evidence['resource_context']['turn_ref']
                                    or used.operation_id != row.operation_id):
                                raise ValueError('Invalid resource turn receipt')
                    elif request.kind == 'spend_hit_die':
                        self._check_hit_die(session, character, request, row.version)
                    if request.kind == 'revert_state':
                        self._check_revert(session, character.id, request.target_version, row.version)
                        state = deepcopy(validated[request.target_version]['state'])
                    else:
                        state = self._apply_state(current_adapter, previous['state'], request, evidence)
            elif row.kind == 'level_up':
                if (len(data['steps']) != len(previous['data']['steps']) + 1
                        or data['steps'][:-1] != previous['data']['steps']):
                    raise ValueError('Invalid level transition')
                advanced, expected = adapter.adapter.advance(previous['data'], data['steps'][-1])
                if advanced != data or expected != derived:
                    raise ValueError('Invalid level revision')
                state = current_adapter.reconcile(previous['state'], previous_adapter) if previous['state'] else {}
            elif row.kind == 'rollback':
                target = validated.get(row.restored_version)
                if target is None or data != target['data'] or derived != target['derived']:
                    raise ValueError('Invalid rollback revision')
                state = current_adapter.reconcile(previous['state'], previous_adapter) if previous['state'] else {}
            elif row.kind == 'level_up_cancel':
                # Retour au niveau d'avant la montée qui précède, par le MJ humain qui l'a annulée.
                audit = session.get(LevelUpCancellation, character.id + '/' + row.operation_id)
                target = validated.get(row.restored_version)
                cancelled = validated.get(row.restored_version + 1)
                if (audit is None or audit.version != row.version or audit.actor_sub != row.actor_sub
                        or audit.cancelled_version != row.restored_version + 1 or not row.actor_sub.startswith('user/')
                        or kinds.get(row.restored_version + 1) != 'level_up' or target is None or cancelled is None
                        or previous['data'] != cancelled['data']
                        or data != target['data'] or derived != target['derived']):
                    raise ValueError('Invalid level-up cancellation')
                state = current_adapter.reconcile(previous['state'], previous_adapter) if previous['state'] else {}
            elif row.kind == 'choices':
                if previous['state'] or previous['data']['steps'] or data['steps']:
                    raise ValueError('Invalid choice revision')
                state = {}
            elif data == previous['data'] and derived == previous['derived']:
                # Metadata revisions carry the same mechanically validated payload.
                state = deepcopy(previous['state'])
            else:
                raise ValueError('Unsupported revision')
            if state != source['state']:
                raise ValueError('Invalid state snapshot')
            validated[row.version] = deepcopy(source)
            previous = source
            previous_adapter = current_adapter
        if events or limit not in validated:
            raise ValueError('Missing or extra journal revision')
        result = validated[limit]
        if through is None and result != self._payload(character):
            raise ValueError('Invalid persisted state')
        return result['state']

    def _mutate(self, principal, character_id, request, catalog, kind):
        with Session(self.engine) as session:
            character = self._owned(session, character_id, principal, 'characters:write')
            if character.state == {}:
                return super()._mutate(principal, character_id, request, catalog, kind)
            operation = request.operation()
            request_hash = self._digest({'kind': kind, **request.model_dump()})
            adapter = self._trusted(character, catalog)
            if adapter.game is None:
                raise UnsupportedMechanics('legacy_state_progression')
            self._replay(session, character, adapter)
            previous = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                          Revision.version <= character.version,
                                                          Revision.operation_id == operation)).first()
            if previous:
                if previous.kind != kind or previous.request_sha256 != request_hash:
                    raise VersionConflict('Conflicting operation')
                self._replay(session, character, adapter, through=previous.version)
                return deepcopy(previous.snapshot) | {'id': character_id, 'version': previous.version}
            if character.version != request.expected_version:
                raise VersionConflict('Stale version')
            target = None
            if kind == 'level_up':
                data, derived = adapter.adapter.advance(character.data, request.change)
            else:
                row = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                         Revision.version <= character.version,
                                                         Revision.version == request.target_version)).first()
                if row is None:
                    raise LookupError('Not found')
                data, derived = adapter.adapter.rebuild(row.snapshot['data'])
                target = request.target_version
            migrated = StateAdapter(adapter.adapter, data, derived)
            state = migrated.reconcile(character.state, adapter)
            changed = session.execute(update(Character).where(Character.id == character_id,
                                     Character.owner_sub == character.owner_sub,
                                     Character.version == request.expected_version).values(
                                         data=data, derived=derived, state=state,
                                         version=request.expected_version + 1,
                                         updated_at=datetime.now(timezone.utc)))
            if changed.rowcount != 1:
                raise VersionConflict('Stale version')
            session.refresh(character)
            self._append(session, character, principal['sub'], operation, kind, request_hash, target)
            result = self._payload(character) | {'id': character_id, 'version': character.version}
            session.commit()
            return result

    def rollback(self, principal, character_id, value, catalog):
        with Session(self.engine) as session:
            if self._owned(session, character_id, principal, 'characters:write').campaign_ref is not None:
                raise UnsupportedMechanics('campaign_rollback')
        return self._mutate(principal, character_id, Rollback.model_validate(value), catalog, 'rollback')

    def cancel_level_up(self, principal, character_id, value, catalog, request_id):
        """XP-12 : le MJ humain de la campagne annule la dernière montée de niveau d'une fiche.

        La fiche revient aux données de la révision d'avant cette montée (rebâties par l'adaptateur) ; l'état de
        table est gardé et réconcilié comme pour une montée. Seule la dernière montée s'annule, et seulement si la
        fiche n'a pas changé de niveau ou de choix depuis. Le niveau redevient en attente : le joueur la refait avec
        l'assistant. Journal : une révision ``level_up_cancel`` au nom du MJ et sa trace (raison, dé de vie)."""
        request = CancelLevelUp.model_validate(value)
        operation = request.operation()
        request_hash = self._digest({'kind': 'level_up_cancel', **request.model_dump()})
        with Session(self.engine) as session:
            character, actor, source = self._state_owned(session, character_id, principal, 'characters:state')
            if source != 'human_gm':
                raise PermissionError('Human GM required')
            adapter = self._trusted(character, catalog)
            if character.state:
                if adapter.game is None:
                    raise UnsupportedMechanics('legacy_state_progression')
                self._replay(session, character, adapter)
            previous = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                          Revision.version <= character.version,
                                                          Revision.operation_id == operation)).first()
            if previous:
                if previous.kind != 'level_up_cancel' or previous.request_sha256 != request_hash:
                    raise VersionConflict('Conflicting operation')
                return deepcopy(previous.snapshot) | {'id': character_id, 'version': previous.version}
            if character.version != request.expected_version:
                raise VersionConflict('Stale version')
            last = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                      Revision.kind == 'level_up')
                                .order_by(Revision.version.desc())).first()
            # Une montée faite avant le rattachement à cette campagne (seul, ou dans une autre) n'est pas au MJ.
            moved = last is not None and session.exec(select(Revision).where(
                Revision.character_id == character_id, Revision.version > last.version,
                Revision.kind.in_(('campaign', 'detach_campaign')))).first() is not None
            if last is None or moved or last.snapshot['data'] != character.data:
                raise VersionConflict('No level-up to cancel', 'level_up_not_cancellable')
            from .experience import CharacterProgress, current_level
            cancelled_level = current_level(character)
            before = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                        Revision.version == last.version - 1)).first()
            data, derived = adapter.adapter.rebuild(before.snapshot['data'])
            if derived != before.snapshot['derived']:
                raise ValueError('Invalid derived revision')
            state = (StateAdapter(adapter.adapter, data, derived).reconcile(character.state, adapter)
                     if character.state else {})
            changed = session.execute(update(Character).where(Character.id == character_id,
                                     Character.version == request.expected_version).values(
                                         data=data, derived=derived, state=state,
                                         version=request.expected_version + 1,
                                         updated_at=datetime.now(timezone.utc)))
            if changed.rowcount != 1:
                raise VersionConflict('Stale version')
            session.refresh(character)
            self._append(session, character, actor, operation, 'level_up_cancel', request_hash, before.version)
            roll = last.snapshot['data']['steps'][-1].get('hit_points', {}).get('roll')
            session.add(LevelUpCancellation(id=character_id + '/' + operation, character_id=character_id,
                                            operation_id=operation, version=character.version,
                                            cancelled_version=last.version, actor_sub=actor, request_id=request_id,
                                            reason=request.reason, hit_points_roll=roll))
            # Le niveau annulé redevient en attente, même si de l'XP attribuée depuis l'avait effacé.
            progress = session.get(CharacterProgress, character_id) or CharacterProgress(
                character_id=character_id, campaign_ref=character.campaign_ref, xp=0)
            progress.pending_level = max(progress.pending_level or 0, cancelled_level)
            session.add(progress)
            result = self._payload(character) | {'id': character_id, 'version': character.version}
            session.commit()
            return result

    def operate(self, principal, character_id, value, catalog, *, server_context=None, require_sources=None,
                request_id=None, before_commit=None, item_proposal=None):
        lang = catalog.get('lang', 'en')
        try:
            return self._operate(principal, character_id, value, catalog, server_context, require_sources, request_id,
                                 before_commit, item_proposal)
        except ValidationError:
            raise CreationValidationError([{
                'code': 'invalid_state_operation', 'path': 'operation',
                'message': 'Invalid state operation.' if lang == 'en' else 'Opération d’état invalide.',
            }]) from None

    def _operate(self, principal, character_id, value, catalog, server_context=None, require_sources=None,
                 request_id=None, before_commit=None, item_proposal=None):
        request = Operation.validate_python(value)
        if request.kind in ('gift_out', 'gift_in', 'force_out', 'force_in'):
            raise PermissionError('Transfer legs require atomic two-character operation')
        operation = request.operation()
        payload = request.model_dump()
        request_hash = self._digest(payload)
        with Session(self.engine) as session:
            # Inventory requires write; game counters require state.
            scope = ('characters:grant' if request.kind in ('grant_ability', 'restore_ability', 'remove_ability',
                                                           'grant_item', 'confiscate_item') else
                     'characters:write' if request.kind in ('initialize', 'equip', 'add_item', 'remove_item') else
                     'characters:state')
            character, actor, actor_source = self._state_owned(session, character_id, principal, scope)
            if (request.kind in ('add_item', 'remove_item') and character.campaign_ref is not None
                    and item_proposal is None):
                # Only exception: a campaign GM proposal the owner accepts (core/table_flow.py),
                # audited below with the proposal as reason.
                raise PermissionError('Campaign inventory requires audited grant or transfer')
            if require_sources is not None and actor_source not in require_sources:
                raise PermissionError('Forbidden')
            if request.kind == 'initialize':
                self._actor(principal, 'characters:state')
            adapter = self._trusted(character, catalog)
            self._replay(session, character, adapter)
            previous = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                          Revision.version <= character.version,
                                                          Revision.operation_id == operation)).first()
            if previous:
                if previous.actor_sub != actor or previous.kind != 'state:' + request.kind or previous.request_sha256 != request_hash:
                    raise VersionConflict('Conflicting operation')
                if server_context is not None and request.kind in ('short_rest', 'long_rest'):
                    # A retry must restate the same declaration, not just reuse the operation id.
                    stored = session.exec(select(StateEvidence).where(
                        StateEvidence.character_id == character_id, StateEvidence.operation_id == operation)).first()
                    if stored is None or any(stored.payload['trusted'].get(key) != value
                                             for key, value in server_context.items() if key != 'rest_id'):
                        raise VersionConflict('Conflicting rest declaration')
                self._replay(session, character, adapter, through=previous.version)
                return deepcopy(previous.snapshot) | {'id': character_id, 'version': previous.version}
            if character.version != request.expected_version:
                raise VersionConflict('Stale version')
            instance = str(request.instance_id) if request.kind in ('grant_item', 'confiscate_item') and request.instance_id else None
            if request.kind in ('grant_item', 'confiscate_item') and instance:
                existing_instance = session.get(ItemInstance, instance)
                if request.kind == 'grant_item':
                    if existing_instance is not None:
                        raise ValueError('Item instance already issued')
                    if character.campaign_ref is None:
                        raise ValueError('Marked item requires campaign')
                    session.add(ItemInstance(id=instance, campaign_ref=character.campaign_ref,
                                             ref=request.ref, binding=request.binding,
                                             holder_id=character_id))
                elif (existing_instance is None or existing_instance.retired
                      or existing_instance.holder_id != character_id
                      or existing_instance.campaign_ref != character.campaign_ref
                      or existing_instance.ref != request.ref or existing_instance.binding != request.binding):
                    raise ValueError('Item instance registry mismatch')
                else:
                    existing_instance.holder_id = None
                    existing_instance.retired = True
                    session.add(existing_instance)
            evidence = self._evidence_for(session, character, request, adapter, server_context)
            if request.kind == 'initialize':
                if character.state != {}:
                    raise ValueError('State already initialized')
                state = adapter.initial(wear_armor=request.wear_armor)
            elif request.kind == 'revert_state':
                if actor_source == 'player':
                    raise PermissionError('Forbidden')
                self._check_revert(session, character_id, request.target_version, character.version + 1)
                state = self._replay(session, character, adapter, through=request.target_version)
            else:
                if character.state == {}:
                    raise ValueError('State initialization required')
                state = self._apply_state(adapter, character.state, request, evidence)
            changed = session.execute(update(Character).where(Character.id == character_id,
                                     Character.owner_sub == character.owner_sub,
                                     Character.version == request.expected_version).values(
                                         state=state, version=request.expected_version + 1,
                                         updated_at=datetime.now(timezone.utc)))
            if changed.rowcount != 1:
                raise VersionConflict('Stale version')
            session.refresh(character)
            self._append(session, character, actor, operation, 'state:' + request.kind, request_hash)
            session.add(StateEvent(id='state-event/' + str(uuid4()), character_id=character_id,
                                   version=character.version, actor_sub=actor, actor_source=actor_source,
                                   operation_id=operation, kind=request.kind, request=payload))
            if request.kind in ('grant_ability', 'use_ability', 'remove_ability', 'restore_ability'):
                session.add(AbilityAudit(id=character_id + '/' + operation, character_id=character_id,
                                         operation_id=operation, version=character.version,
                                         request_id=request_id or str(uuid4()),
                                         service=actor if actor_source == 'agent' else None,
                                         reason=request.reason))
            if request.kind in ('add_item', 'remove_item') and character.campaign_ref is not None:
                session.add(ItemAudit(id=character_id + '/' + operation, character_id=character_id,
                                      operation_id=operation, version=character.version,
                                      request_id=request_id or str(uuid4()), service=None,
                                      reason=item_proposal))
            if request.kind == 'consume_item':
                session.add(ItemAudit(id=character_id + '/' + operation, character_id=character_id,
                                      operation_id=operation, version=character.version,
                                      request_id=request_id or str(uuid4()),
                                      service=actor if actor_source == 'agent' else None,
                                      reason='rules:' + request.spell))
            if request.kind in ('grant_item', 'confiscate_item'):
                session.add(ItemAudit(id=character_id + '/' + operation, character_id=character_id,
                                      operation_id=operation, version=character.version,
                                      request_id=request_id or str(uuid4()),
                                      service=actor if actor_source == 'agent' else None,
                                      reason=request.reason))
            if evidence is not None:
                session.add(StateEvidence(id='state-evidence/' + str(uuid4()), character_id=character_id,
                                          operation_id=operation, version=character.version,
                                          payload=evidence, checksum=self._digest(evidence)))
                if request.kind == 'spend_resource' and 'resource_context' in evidence:
                    rule = adapter.game['resources'][request.ref]
                    if 'once_per_turn' in rule['preconditions']:
                        session.add(ResourceTurn(id='resource-turn/' + str(uuid4()), character_id=character_id,
                                                 resource_ref=request.ref, turn_ref=evidence['resource_context']['turn_ref'],
                                                 operation_id=operation, version=character.version))
                if request.kind in ('short_rest', 'long_rest'):
                    session.add(CompletedRest(id='completed-rest/' + str(uuid4()), character_id=character_id,
                                              rest_id=evidence['rest_id'], operation_id=operation,
                                              version=character.version, kind=request.kind,
                                              started_at=evidence['trusted']['started_at'],
                                              ended_at=evidence['trusted']['ended_at']))
            result = self._payload(character) | {'id': character_id, 'version': character.version}
            if before_commit is not None:
                # Same transaction: a linked record (GM proposal) closes with the revision or not at all.
                before_commit(session, character, actor_source)
            session.commit()
            return result
