"""Private state operations, audited in the same transaction as sheet revisions.

Facades must refresh identity before every call. Campaign and service writes
remain refused until ticket07 supplies trusted membership authorization.
"""
from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

from pydantic import ValidationError
from sqlalchemy import Column, JSON, UniqueConstraint, update
from sqlmodel import SQLModel, Field as SQLField, Session, select

from .character import Character
from .creation import CreationValidationError
from .game_state import Operation, StateAdapter
from .history import Revision, VersionConflict
from .progression_history import ProgressionHistory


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


class StateHistory(ProgressionHistory):
    def __init__(self, engine):
        super().__init__(engine)
        SQLModel.metadata.create_all(engine, tables=[StateEvent.__table__])

    def _trusted(self, character, catalog):
        adapter = self._adapter(catalog, character.owner_sub, character)
        data, derived = adapter.rebuild(character.data)
        if derived != character.derived:
            raise ValueError('Invalid derived state')
        return StateAdapter(adapter, data, derived)

    def get_state(self, principal, character_id, catalog):
        with Session(self.engine) as session:
            character = self._owned(session, character_id, principal, 'characters:read')
            adapter = self._trusted(character, catalog)
            self._replay(session, character, adapter)
            return self._payload(character) | {'id': character.id, 'version': character.version}

    def _replay(self, session, character, adapter, *, through=None):
        """Recompute every accepted operation; a checksum alone is not approval."""
        # Character was loaded before these reads. Append-only events up to that
        # version describe its snapshot even if another writer has since committed.
        query = select(StateEvent).where(StateEvent.character_id == character.id,
                                         StateEvent.version <= character.version).order_by(StateEvent.version)
        events = session.exec(query).all()
        state = {}
        last_version = None
        for event in events:
            if through is not None and event.version > through:
                break
            request = Operation.validate_python(event.request)
            if (request.operation() != event.operation_id or request.kind != event.kind
                    or event.actor_sub != character.owner_sub or event.actor_source != 'player'
                    or request.expected_version + 1 != event.version
                    or (last_version is not None and event.version != last_version + 1)):
                raise ValueError('Invalid state journal')
            if state == {}:
                if request.kind != 'initialize':
                    raise ValueError('State initialization missing')
                state = adapter.initial()
            elif request.kind == 'initialize':
                raise ValueError('State already initialized')
            else:
                state = adapter.apply(state, request)
            revision = session.exec(select(Revision).where(Revision.character_id == character.id,
                                                          Revision.version == event.version)).first()
            expected = self._payload(character) | {'state': state}
            if (revision is None or revision.operation_id != event.operation_id
                    or revision.actor_sub != event.actor_sub or revision.kind != 'state:' + event.kind
                    or revision.request_sha256 != self._digest(event.request)
                    or self._digest(revision.snapshot) != revision.snapshot_sha256
                    or revision.snapshot != expected):
                raise ValueError('Invalid state revision')
            last_version = event.version
        if through is not None:
            if last_version != through:
                raise ValueError('Missing state receipt')
        elif state != character.state or (state != {} and last_version != character.version):
            raise ValueError('Invalid persisted state')
        return state

    def operate(self, principal, character_id, value, catalog):
        lang = catalog.get('lang', 'en')
        try:
            return self._operate(principal, character_id, value, catalog)
        except ValidationError:
            raise CreationValidationError([{
                'code': 'invalid_state_operation', 'path': 'operation',
                'message': 'Invalid state operation.' if lang == 'en' else 'Opération d’état invalide.',
            }]) from None

    def _operate(self, principal, character_id, value, catalog):
        request = Operation.validate_python(value)
        operation = request.operation()
        payload = request.model_dump()
        request_hash = self._digest(payload)
        with Session(self.engine) as session:
            # Inventory requires write; game counters require state.
            scope = 'characters:write' if request.kind in ('initialize', 'equip', 'add_item', 'remove_item') else 'characters:state'
            character = self._owned(session, character_id, principal, scope)
            actor = character.owner_sub
            if request.kind == 'initialize':
                self._actor(principal, 'characters:state')
            adapter = self._trusted(character, catalog)
            self._replay(session, character, adapter)
            previous = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                          Revision.version <= character.version,
                                                          Revision.operation_id == operation)).first()
            if previous:
                if previous.kind != 'state:' + request.kind or previous.request_sha256 != request_hash:
                    raise VersionConflict('Conflicting operation')
                self._replay(session, character, adapter, through=previous.version)
                return deepcopy(previous.snapshot) | {'id': character_id, 'version': previous.version}
            if character.version != request.expected_version:
                raise VersionConflict('Stale version')
            if request.kind == 'initialize':
                if character.state != {}:
                    raise ValueError('State already initialized')
                state = adapter.initial()
            else:
                if character.state == {}:
                    raise ValueError('State initialization required')
                state = adapter.apply(character.state, request)
            changed = session.execute(update(Character).where(Character.id == character_id,
                                     Character.owner_sub == actor,
                                     Character.version == request.expected_version).values(
                                         state=state, version=request.expected_version + 1,
                                         updated_at=datetime.now(timezone.utc)))
            if changed.rowcount != 1:
                raise VersionConflict('Stale version')
            session.refresh(character)
            self._append(session, character, actor, operation, 'state:' + request.kind, request_hash)
            session.add(StateEvent(id='state-event/' + str(uuid4()), character_id=character_id,
                                   version=character.version, actor_sub=actor, actor_source='player',
                                   operation_id=operation, kind=request.kind, request=payload))
            result = self._payload(character) | {'id': character_id, 'version': character.version}
            session.commit()
            return result
