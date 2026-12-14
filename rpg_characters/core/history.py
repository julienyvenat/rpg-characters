"""Owner-only private sheet revisions; verified principals enter at the facade.

No facade is exposed yet. Account/membership freshness must be checked by the
caller before every invocation, including retries (REST ticket07).
"""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
from uuid import UUID, uuid4

from pydantic import Field
from sqlalchemy import Column, JSON, UniqueConstraint, update
from sqlmodel import SQLModel, Field as SQLField, Session, select

from .character import Character, DndAdapter, DndSheet, StrictModel, UnsupportedMechanics
from .mechanics import validate_snapshot
from .rules import encode

MAX_REVISION_BYTES = 256 * 1024


class Revision(SQLModel, table=True):
    __table_args__ = (UniqueConstraint('character_id', 'version'),
                      UniqueConstraint('character_id', 'operation_id'))
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(foreign_key='character.id', index=True)
    version: int
    actor_sub: str
    operation_id: str
    request_sha256: str
    kind: str
    restored_version: int | None = None
    created_at: datetime = SQLField(default_factory=lambda: datetime.now(timezone.utc))
    snapshot: dict = SQLField(sa_column=Column(JSON, nullable=False))
    snapshot_sha256: str


class Mutation(StrictModel):
    expected_version: int = Field(ge=1)
    operation_id: str = Field(min_length=36, max_length=36)

    def operation(self):
        if str(UUID(self.operation_id)) != self.operation_id:
            raise ValueError('Invalid operation')
        return self.operation_id


class Rollback(Mutation):
    target_version: int = Field(ge=1)


class VersionConflict(ValueError):
    """409. ``code`` is the stable detail code shown to an already authorized owner."""
    def __init__(self, message='', code='version_conflict'):
        super().__init__(message)
        self.code = code


class SheetHistory:
    """Atomic append-only core for private derived-value sheets, SQLite or SQL.

    Creation validation is separate: imports here retain derived_values_only.
    Campaign/state operations are refused until their trusted validators exist.
    """
    def __init__(self, engine):
        self.engine = engine
        SQLModel.metadata.create_all(engine, tables=[Character.__table__, Revision.__table__])
        from .schema import optional_character_universe, optional_character_archive, optional_character_continuation
        optional_character_universe(engine, Character.__table__)
        optional_character_archive(engine)
        optional_character_continuation(engine)

    @staticmethod
    def _actor(principal, scope):
        if (not isinstance(principal, dict) or principal.get('token_use') != 'user'
                or not isinstance(principal.get('sub'), str)
                or not principal['sub'].startswith('user/')
                or scope not in principal.get('scope', [])):
            raise PermissionError('Forbidden')
        return principal['sub']

    def _owned(self, session, character_id, principal, scope):
        actor = self._actor(principal, scope)
        character = session.get(Character, character_id)
        if character is None or character.archived_at is not None or character.owner_sub != actor:
            raise LookupError('Not found')
        if character.campaign_ref is not None:
            self._campaign_owner(principal, character, scope)
        return character

    def _campaign_owner(self, principal, character, scope):
        """Owner-only access to a campaign sheet; the base core has no live membership provider."""
        raise UnsupportedMechanics('campaign_authorization')

    @staticmethod
    def _payload(character):
        return {'data': deepcopy(character.data), 'derived': deepcopy(character.derived),
                'state': deepcopy(character.state), 'edition_id': character.edition_id,
                'adapter_version': character.adapter_version, 'mechanics_sha256': character.mechanics_sha256}

    @staticmethod
    def _digest(value):
        return hashlib.sha256(encode(value, MAX_REVISION_BYTES)).hexdigest()

    def _append(self, session, character, actor, operation, kind, request_hash, target=None):
        payload = self._payload(character)
        session.add(Revision(id='character-event/' + str(uuid4()), character_id=character.id,
                             version=character.version, actor_sub=actor, operation_id=operation,
                             kind=kind, restored_version=target, request_sha256=request_hash,
                             snapshot=payload, snapshot_sha256=self._digest(payload)))

    def import_sheet(self, principal, value, catalog, *, name, universe_ref):
        """Persist a bounded sheet without claiming validated creation choices."""
        actor = self._actor(principal, 'characters:write')
        if not isinstance(name, str) or not 1 <= len(name) <= 200:
            raise ValueError('Invalid name')
        if (not isinstance(universe_ref, str) or not universe_ref.startswith('codex:universe/')
                or len(universe_ref) > 128):
            raise ValueError('Invalid universe')
        sheet = DndSheet.model_validate(value).model_dump()
        snapshot = validate_snapshot(catalog, lang=catalog.get('lang', 'en'))
        derived = DndAdapter().compute(sheet, snapshot)
        character = Character(id='character/' + str(uuid4()), owner_sub=actor,
                              universe_ref=universe_ref, name=name, data=sheet, derived=derived)
        with Session(self.engine) as session:
            session.add(character)
            self._append(session, character, actor, str(uuid4()), 'import', self._digest(sheet))
            session.commit()
            return character.id

    def get(self, principal, character_id):
        with Session(self.engine) as session:
            character = self._owned(session, character_id, principal, 'characters:read')
            return self._payload(character) | {'id': character.id, 'version': character.version}

    def list(self, principal, character_id, *, limit=50, offset=0):
        if type(limit) is not int or type(offset) is not int or not 1 <= limit <= 200 or offset < 0:
            raise ValueError('Invalid pagination')
        with Session(self.engine) as session:
            self._owned(session, character_id, principal, 'characters:read')
            rows = session.exec(select(Revision).where(Revision.character_id == character_id)
                                .order_by(Revision.version).offset(offset).limit(limit)).all()
            return [deepcopy(row.model_dump()) for row in rows]

    def rollback(self, principal, character_id, value, catalog):
        request = Rollback.model_validate(value)
        operation = request.operation()
        request_hash = self._digest({'kind': 'rollback', **request.model_dump()})
        with Session(self.engine) as session:
            character = self._owned(session, character_id, principal, 'characters:write')
            previous = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                          Revision.operation_id == operation)).first()
            if previous:
                if previous.request_sha256 != request_hash:
                    raise VersionConflict('Conflicting operation')
                if (self._digest(previous.snapshot) != previous.snapshot_sha256
                        or set(previous.snapshot) != {'data', 'derived', 'state', 'edition_id',
                                                      'adapter_version', 'mechanics_sha256'}):
                    raise ValueError('Corrupt revision')
                DndSheet.model_validate(previous.snapshot['data'])
                return deepcopy(previous.snapshot) | {'id': character_id, 'version': previous.version}
            if character.version != request.expected_version:
                raise VersionConflict('Stale version')
            row = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                     Revision.version == request.target_version)).first()
            if row is None:
                raise LookupError('Not found')
            if self._digest(row.snapshot) != row.snapshot_sha256:
                raise ValueError('Corrupt revision')
            source = row.snapshot
            if set(source) != {'data', 'derived', 'state', 'edition_id', 'adapter_version', 'mechanics_sha256'}:
                raise ValueError('Invalid revision')
            if (source['state'] != {} or source['edition_id'] != character.edition_id
                    or source['adapter_version'] != character.adapter_version
                    or source['mechanics_sha256'] != character.mechanics_sha256):
                raise UnsupportedMechanics('revision_migration_or_state')
            snapshot = validate_snapshot(catalog, lang=catalog.get('lang', 'en'), version=character.adapter_version)
            if snapshot['data']['sha256'] != character.mechanics_sha256:
                raise ValueError('Wrong catalogue')
            data = DndSheet.model_validate(source['data']).model_dump()
            derived = DndAdapter().compute(data, snapshot)
            if derived != source['derived']:
                raise ValueError('Invalid derived revision')
            now = datetime.now(timezone.utc)
            changed = session.execute(update(Character).where(Character.id == character_id,
                                     Character.owner_sub == character.owner_sub,
                                     Character.version == request.expected_version).values(
                                         data=data, derived=derived, state={},
                                         version=request.expected_version + 1, updated_at=now))
            if changed.rowcount != 1:
                raise VersionConflict('Stale version')
            session.refresh(character)
            self._append(session, character, principal['sub'], operation, 'rollback', request_hash,
                         request.target_version)
            result = self._payload(character) | {'id': character_id, 'version': character.version}
            session.commit()
            return result
