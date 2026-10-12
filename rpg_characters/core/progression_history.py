"""Atomic creation, single-level advancement and append-only historical rollback."""
from copy import deepcopy
from datetime import datetime, timezone

from pydantic import Field
from sqlalchemy import update
from sqlmodel import Session, select

from .character import Character, UnsupportedMechanics
from .creation_rolls import AbilityRolls
from .history import SheetHistory, Revision, Mutation, Rollback, VersionConflict
from .progression_adapter import ProgressionAdapter, PROGRESSION_VERSION


class LevelUp(Mutation):
    change: dict = Field(max_length=25)


class ProgressionHistory(SheetHistory):
    def __init__(self, engine):
        super().__init__(engine)
        self.rolls = AbilityRolls(engine)

    def _adapter(self, catalog, owner, character=None):
        adapter = ProgressionAdapter(catalog, rolls=self.rolls, owner=owner)
        if character is not None and (character.adapter_version != PROGRESSION_VERSION
                                      or character.edition_id != adapter.catalog['edition_id']
                                      or character.mechanics_sha256 != adapter.catalog['sha256']):
            raise UnsupportedMechanics('revision_migration')
        return adapter

    def create(self, principal, choices, catalog, *, name, universe_ref):
        owner = self._actor(principal, 'characters:write')
        if not isinstance(name, str) or not 1 <= len(name) <= 200:
            raise ValueError('Invalid name')
        if (not isinstance(universe_ref, str) or not universe_ref.startswith('codex:universe/')
                or len(universe_ref) > 128):
            raise ValueError('Invalid universe')
        self._digest(choices)
        adapter = self._adapter(catalog, owner)
        data, derived = adapter.create(choices)
        from uuid import uuid4
        character = Character(id='character/' + str(uuid4()), owner_sub=owner,
                              universe_ref=universe_ref, name=name, data=data, derived=derived,
                              adapter_version=adapter.catalog['version'], mechanics_sha256=adapter.catalog['sha256'])
        with Session(self.engine) as session:
            session.add(character)
            self._append(session, character, owner, str(uuid4()), 'creation', self._digest(choices))
            session.commit()
            return character.id

    def _revision(self, row, character, adapter):
        source = row.snapshot
        if (self._digest(source) != row.snapshot_sha256 or set(source) != set(self._payload(character))
                or source['state'] != {} or source['edition_id'] != character.edition_id
                or source['adapter_version'] != character.adapter_version
                or source['mechanics_sha256'] != character.mechanics_sha256):
            raise ValueError('Invalid revision')
        data, derived = adapter.rebuild(source['data'])
        if derived != source['derived']:
            raise ValueError('Invalid derived revision')
        return data, derived

    def _mutate(self, principal, character_id, request, catalog, kind):
        operation = request.operation()
        request_hash = self._digest({'kind': kind, **request.model_dump()})
        with Session(self.engine) as session:
            character = self._owned(session, character_id, principal, 'characters:write')
            adapter = self._adapter(catalog, principal['sub'], character)
            if character.state != {}:
                raise UnsupportedMechanics('state_progression_or_rollback')
            previous = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                          Revision.operation_id == operation)).first()
            if previous:
                if previous.request_sha256 != request_hash:
                    raise VersionConflict('Conflicting operation')
                self._revision(previous, character, adapter)
                return deepcopy(previous.snapshot) | {'id': character_id, 'version': previous.version}
            if character.version != request.expected_version:
                raise VersionConflict('Stale version')
            if kind == 'level_up':
                data, derived = adapter.advance(character.data, request.change)
                target = None
            else:
                row = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                         Revision.version == request.target_version)).first()
                if row is None:
                    raise LookupError('Not found')
                data, derived = self._revision(row, character, adapter)
                target = request.target_version
            changed = session.execute(update(Character).where(Character.id == character_id,
                                     Character.owner_sub == character.owner_sub,
                                     Character.version == request.expected_version).values(
                                         data=data, derived=derived, state={},
                                         version=request.expected_version + 1,
                                         updated_at=datetime.now(timezone.utc)))
            if changed.rowcount != 1:
                raise VersionConflict('Stale version')
            session.refresh(character)
            self._append(session, character, principal['sub'], operation, kind, request_hash, target)
            result = self._payload(character) | {'id': character_id, 'version': character.version}
            session.commit()
            return result

    def level_up(self, principal, character_id, value, catalog):
        return self._mutate(principal, character_id, LevelUp.model_validate(value), catalog, 'level_up')

    def rollback(self, principal, character_id, value, catalog):
        # Legacy derived-only imports remain governed by their original adapter.
        with Session(self.engine) as session:
            character = self._owned(session, character_id, principal, 'characters:write')
            legacy = character.adapter_version != PROGRESSION_VERSION
        if legacy:
            return super().rollback(principal, character_id, value, catalog)
        return self._mutate(principal, character_id, Rollback.model_validate(value), catalog, 'rollback')
