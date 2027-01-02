"""GM proposals confirmed by the player, GM story notes and d20 rolls on a sheet.

A proposal never changes the sheet by itself. The owner accepts it (the change is
applied as an ordinary journalised state operation, in the same transaction that
closes the proposal), declares it "already done" (closed, never applied) or rejects
it. Every write is idempotent by operation id and refuses a conflicting replay.
"""
from copy import deepcopy
from datetime import datetime, timezone
import secrets
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import Field, model_validator
from rpg_kit.identity import require_scope
from sqlalchemy import Column, JSON, UniqueConstraint, update
from sqlmodel import SQLModel, Field as SQLField, Session, select

from .character import Character, StrictModel, UnsupportedMechanics, text_only
from .game_state import Operation
from .history import Mutation, VersionConflict

PROPOSABLE = ('damage', 'heal', 'temporary_hp', 'add_condition', 'remove_condition', 'add_item', 'remove_item')
GM_SOURCES = ('human_gm', 'agent')


def _uuid(value):
    return Mutation(expected_version=1, operation_id=value).operation()


class CreateProposal(StrictModel):
    operation_id: str = Field(min_length=36, max_length=36)
    change: dict
    message: str = Field(default='', max_length=500)

    @model_validator(mode='after')
    def known_change(self):
        _uuid(self.operation_id)
        if self.change.get('kind') not in PROPOSABLE or {'expected_version', 'operation_id'} & set(self.change):
            raise ValueError('Unsupported proposal')
        # Reuse the state operation validators; version and id are set at confirmation.
        Operation.validate_python({**self.change, 'expected_version': 1, 'operation_id': self.operation_id})
        return self


class DecideProposal(StrictModel):
    operation_id: str = Field(min_length=36, max_length=36)
    decision: Literal['accept', 'already_done', 'reject']
    expected_version: int | None = Field(default=None, ge=1)

    @model_validator(mode='after')
    def version_for_accept(self):
        _uuid(self.operation_id)
        if (self.decision == 'accept') != (self.expected_version is not None):
            raise ValueError('expected_version is required to accept, and only then')
        return self


class ProposePortrait(StrictModel):
    """Direction artistique par univers, lot 5 (DAU-16) : le MJ propose au joueur son portrait au style de l'univers."""
    operation_id: str = Field(min_length=36, max_length=36)

    @model_validator(mode='after')
    def canonical(self):
        _uuid(self.operation_id)
        return self


class CreateNote(StrictModel):
    operation_id: str = Field(min_length=36, max_length=36)
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=8000)
    visibility: Literal['private', 'party'] = 'private'

    @model_validator(mode='after')
    def canonical(self):
        _uuid(self.operation_id)
        return self


class RollRequest(StrictModel):
    operation_id: str = Field(min_length=36, max_length=36)
    check: str = Field(pattern=r'^(initiative|(ability|save|skill)/[a-z_]{3,32})$')
    mode: Literal['auto', 'manual']
    natural: int | None = Field(default=None, ge=1, le=20)
    # Advantage or disadvantage (CDC Jets en un clic, JU-4): two real dice are typed, the right one is kept.
    roll_mode: Literal['normal', 'advantage', 'disadvantage'] = 'normal'
    dice: list[Annotated[int, Field(ge=1, le=20)]] | None = Field(default=None, min_length=2, max_length=2)

    @model_validator(mode='after')
    def manual_result(self):
        _uuid(self.operation_id)
        two = self.roll_mode != 'normal'
        if self.mode == 'auto' and (self.natural is not None or self.dice is not None):
            raise ValueError('An automatic roll must not send its dice')
        if self.mode == 'manual' and (self.natural is None if not two else self.dice is None):
            raise ValueError('A manual roll needs the die result, two dice with advantage or disadvantage')
        if (two and self.natural is not None) or (not two and self.dice is not None):
            raise ValueError('One die for a normal roll, two with advantage or disadvantage')
        return self

    def digest_body(self):
        # Receipts of normal rolls keep the hash they had before advantage existed.
        body = self.model_dump()
        for key, default in (('roll_mode', 'normal'), ('dice', None)):
            if body[key] == default:
                del body[key]
        return body


class Proposal(SQLModel, table=True):
    __table_args__ = (UniqueConstraint('character_id', 'operation_id'),)
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(foreign_key='character.id', index=True)
    campaign_ref: str
    proposer_sub: str
    proposer_source: str
    operation_id: str
    request_sha256: str
    change: dict = SQLField(sa_column=Column(JSON, nullable=False))
    message: str = ''
    status: str = 'pending'
    created_at: datetime = SQLField(default_factory=lambda: datetime.now(timezone.utc))
    decided_at: datetime | None = None
    decided_by: str | None = None
    decision_operation_id: str | None = None
    decision_sha256: str | None = None
    applied_version: int | None = None


class CharacterNote(SQLModel, table=True):
    __table_args__ = (UniqueConstraint('character_id', 'operation_id'),)
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(foreign_key='character.id', index=True)
    author_sub: str
    author_source: str
    operation_id: str
    request_sha256: str
    title: str
    body: str
    visibility: str
    created_at: datetime = SQLField(default_factory=lambda: datetime.now(timezone.utc))


class RollReceipt(SQLModel, table=True):
    __table_args__ = (UniqueConstraint('actor_sub', 'operation_id'),)
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(foreign_key='character.id', index=True)
    actor_sub: str
    operation_id: str
    request_sha256: str
    result: dict = SQLField(sa_column=Column(JSON, nullable=False))


def _job_asset(job):
    """`media:asset/<uuid>` d'un job media terminé, sinon None."""
    if job.get('status') != 'done' or not job.get('asset_ids'):
        return None
    asset = job['asset_ids'][0]
    if not isinstance(asset, str) or asset != 'asset/' + str(UUID(asset.removeprefix('asset/'))):
        raise ValueError('Invalid media asset')
    return 'media:' + asset


def d20_total(natural, modifier):
    """The modifier is always added by the server, whichever way the die was rolled. A check or a save never
    crits (SRD 5.2.1, as rpg-rules resolves it)."""
    return {'natural': natural, 'modifier': modifier, 'total': natural + modifier}


class TableFlow:
    """Mixed into CharacterRepository; relies on its authorization and state helpers."""

    def _init_table_flow(self):
        SQLModel.metadata.create_all(self.engine, tables=[Proposal.__table__, CharacterNote.__table__,
                                                          RollReceipt.__table__])

    @staticmethod
    def proposal_view(row, owner=True):
        # Un nouveau portrait n'est montré qu'à son propriétaire : le MJ voit « proposée » ou « répondue » (lot 5).
        change = deepcopy(row.change) if owner or row.change.get('kind') != 'portrait' else {'kind': 'portrait'}
        return {'id': row.id, 'character_id': row.character_id, 'campaign_ref': row.campaign_ref,
                'proposer_source': row.proposer_source, 'change': change, 'message': row.message,
                'status': row.status, 'created_at': row.created_at.isoformat(),
                'decided_at': row.decided_at.isoformat() if row.decided_at else None,
                'applied_version': row.applied_version}

    def _gm(self, session, character_id, principal):
        character, actor, source = self._state_owned(session, character_id, principal, 'characters:state')
        if source not in GM_SOURCES:
            raise PermissionError('Forbidden')
        return character, actor, source

    def propose(self, principal, character_id, value):
        request_hash = self._digest({'kind': 'proposal', **value.model_dump()})
        with Session(self.engine) as session:
            character, actor, source = self._gm(session, character_id, principal)
            text_only(character)
            previous = session.exec(select(Proposal).where(Proposal.character_id == character_id,
                                                           Proposal.operation_id == value.operation_id)).first()
            if previous:
                if previous.proposer_sub != actor or previous.request_sha256 != request_hash:
                    raise VersionConflict('Conflicting operation')
                return self.proposal_view(previous)
            row = Proposal(id='proposal/' + str(uuid4()), character_id=character_id,
                           campaign_ref=character.campaign_ref, proposer_sub=actor, proposer_source=source,
                           operation_id=value.operation_id, request_sha256=request_hash,
                           change=deepcopy(value.change), message=value.message)
            session.add(row)
            session.commit()
            session.refresh(row)
            return self.proposal_view(row)

    def proposals(self, principal, character_id, request_id, *, status=None, limit=50, offset=0):
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            permission = self.permission(character, principal, request_id) if character else None
            if permission is None:
                raise LookupError('Not found')
            if permission != 'full':
                raise PermissionError('Forbidden')
            query = select(Proposal).where(Proposal.character_id == character_id)
            if status is not None:
                query = query.where(Proposal.status == status)
            rows = session.exec(query.order_by(Proposal.created_at, Proposal.id)).all()
            owner = principal.get('token_use') == 'user' and principal.get('sub') == character.owner_sub
            return {'items': [self.proposal_view(row, owner) for row in rows[offset:offset + limit]],
                    'total': len(rows), 'limit': limit, 'offset': offset}

    def decide(self, principal, character_id, proposal_id, value, catalog, portrait=None):
        """`portrait` : (UpdatePortrait, contexte) d'un nouveau portrait accepté, déjà attesté par media."""
        decision_hash = self._digest({'kind': 'proposal_decision', 'proposal': proposal_id, **value.model_dump()})
        with Session(self.engine) as session:
            character, actor, source = self._state_owned(session, character_id, principal, 'characters:state')
            if source != 'player':
                raise PermissionError('Forbidden')
            row = session.get(Proposal, proposal_id)
            if row is None or row.character_id != character_id:
                raise LookupError('Not found')
            if row.status != 'pending':
                # Replay of the same decision returns the closed proposal; anything else conflicts.
                if row.decision_operation_id != value.operation_id or row.decision_sha256 != decision_hash:
                    raise VersionConflict('Proposal already closed')
                return self.proposal_view(row)
            if row.campaign_ref != character.campaign_ref:
                raise VersionConflict('Proposal from another campaign')
            change = deepcopy(row.change)
        if change.get('kind') == 'portrait':
            # « Déjà fait » n'a pas de sens ici : characters le décide seul si le portrait a changé entre-temps.
            if value.decision == 'already_done':
                raise ValueError('Unsupported decision')
            if value.decision == 'accept' and (portrait is None or portrait[0].asset_ref != change.get('asset')):
                raise VersionConflict('Portrait not ready')
        elif portrait is not None:
            raise VersionConflict('Not a portrait proposal')
        status = {'accept': 'applied', 'already_done': 'already_done', 'reject': 'rejected'}[value.decision]
        values = dict(status=status, decided_by=actor, decision_operation_id=value.operation_id,
                      decision_sha256=decision_hash)

        def close(session, applied_version=None, outcome=None):
            closed = session.execute(update(Proposal).where(Proposal.id == proposal_id,
                                                            Proposal.status == 'pending').values(
                decided_at=datetime.now(timezone.utc), applied_version=applied_version,
                **values | ({'status': outcome} if outcome else {})))
            if closed.rowcount != 1:
                raise VersionConflict('Proposal already closed')

        if value.decision == 'accept' and portrait is not None:
            # Chemin ordinaire du portrait (compare-and-swap) ; un portrait changé entre-temps n'est pas écrasé.
            self.update_portrait(principal, character_id, portrait[0], catalog, portrait[1],
                                 previous_portrait=change['previous_asset'], close=close)
        elif value.decision == 'accept':
            operation = {**row.change, 'expected_version': value.expected_version,
                         'operation_id': value.operation_id}
            # Campaign inventory is otherwise only changed by audited grants/transfers: an item
            # given or taken by the GM is accepted by the owner alone and audited with the proposal.
            item = proposal_id if row.change.get('kind') in ('add_item', 'remove_item') else None
            self.operate(principal, character_id, operation, catalog, require_sources={'player'},
                         item_proposal=item,
                         before_commit=lambda session, character, source: close(session, character.version))
        else:
            with Session(self.engine) as session:
                close(session)
                session.commit()
        with Session(self.engine) as session:
            row = session.get(Proposal, proposal_id)
            if row.decision_operation_id != value.operation_id:
                # An accepted change replayed from an earlier, differently closed proposal.
                raise VersionConflict('Proposal already closed')
            return self.proposal_view(row)

    def portrait_proposal_target(self, principal, character_id):
        """MJ de la campagne : le portrait du joueur à refaire, avec la campagne et l'univers du personnage."""
        with Session(self.engine) as session:
            character, _, _ = self._gm(session, character_id, principal)
            if not character.owner_sub or not character.universe_ref or not character.portrait_asset:
                raise ValueError('No portrait to restyle')
            return character.owner_sub, character.campaign_ref, character.universe_ref, character.portrait_asset

    def portrait_proposal_candidates(self, principal, campaign_ref, request_id):
        """« Tous » : les personnages de joueurs de la campagne qui ont un portrait et un univers."""
        require_scope(principal, 'characters:state')
        if (principal.get('campaigns', {}).get(campaign_ref) != 'gm'
                or self.access.check(principal, campaign_ref, request_id) != 'gm'):
            raise PermissionError('Forbidden')
        with Session(self.engine) as session:
            return list(session.exec(select(Character.id).where(
                Character.campaign_ref == campaign_ref, Character.archived_at == None,  # noqa: E711
                Character.owner_sub != None, Character.universe_ref != None,  # noqa: E711
                Character.portrait_asset != None).order_by(Character.id)).all())  # noqa: E711

    def propose_portrait(self, principal, character_id, value, target, job):
        """Proposition au joueur du portrait refait par media (`job`) ; une seule en attente par personnage."""
        request_hash = self._digest({'kind': 'portrait_proposal', **value.model_dump()})
        with Session(self.engine) as session:
            character, actor, source = self._gm(session, character_id, principal)
            previous = session.exec(select(Proposal).where(Proposal.character_id == character_id,
                                                           Proposal.operation_id == value.operation_id)).first()
            if previous:
                if previous.proposer_sub != actor or previous.request_sha256 != request_hash:
                    raise VersionConflict('Conflicting operation')
                return self.proposal_view(previous, owner=False)
            current = (character.owner_sub, character.campaign_ref, character.universe_ref, character.portrait_asset)
            if current != target:
                raise VersionConflict('Character changed during the media call')
            asset = _job_asset(job)
            if asset == target[3]:
                # Fiche inchangée depuis ce portrait : media rend le même job, il n'y a rien de nouveau à proposer.
                raise VersionConflict('Portrait already in the current style')
            now = datetime.now(timezone.utc)
            for old in session.exec(select(Proposal).where(Proposal.character_id == character_id,
                                                           Proposal.status == 'pending')).all():
                if old.change.get('kind') == 'portrait':
                    # Conditionnel, comme la clôture : une réponse du joueur au même moment garde son issue.
                    session.execute(update(Proposal).where(Proposal.id == old.id, Proposal.status == 'pending')
                                    .values(status='rejected', decided_at=now, decided_by=actor))
            row = Proposal(id='proposal/' + str(uuid4()), character_id=character_id,
                           campaign_ref=character.campaign_ref, proposer_sub=actor, proposer_source=source,
                           operation_id=value.operation_id, request_sha256=request_hash,
                           change={'kind': 'portrait', 'previous_asset': target[3], 'job_ref': job['id'],
                                   'asset': asset})
            session.add(row)
            session.commit()
            session.refresh(row)
            return self.proposal_view(row, owner=False)

    def portrait_proposal(self, principal, character_id):
        """Le propriétaire seul : sa proposition de portrait en attente, avec le contexte media de sa fiche."""
        owner, campaign, _ = self.portrait_owner_context(principal, character_id)
        with Session(self.engine) as session:
            # Une proposition d'une campagne quittée depuis ne se montre plus : son portrait appartient à l'autre.
            rows = session.exec(select(Proposal).where(Proposal.character_id == character_id,
                                                       Proposal.campaign_ref == campaign,
                                                       Proposal.status == 'pending')
                                .order_by(Proposal.created_at.desc(), Proposal.id)).all()
            row = next((row for row in rows if row.change.get('kind') == 'portrait'), None)
            return owner, campaign, self.proposal_view(row) if row else None

    def portrait_proposal_ready(self, proposal_id, job):
        """Résultat du job media : le nouveau portrait, ou la fin d'une proposition échouée ou sans nouveauté."""
        with Session(self.engine) as session:
            row = session.get(Proposal, proposal_id)
            if (row is None or row.status != 'pending' or row.change.get('asset')
                    or row.change.get('job_ref') != job['id']):
                return
            asset = _job_asset(job)
            if job['status'] == 'failed' or asset == row.change.get('previous_asset'):
                values = {'status': 'failed' if job['status'] == 'failed' else 'already_done',
                          'decided_at': datetime.now(timezone.utc)}
            elif asset is not None:
                values = {'change': {**row.change, 'asset': asset}}
            else:
                return
            session.execute(update(Proposal).where(Proposal.id == proposal_id, Proposal.status == 'pending')
                            .values(**values))
            session.commit()

    def portrait_acceptance(self, principal, character_id, proposal_id):
        """Le nouveau portrait d'une proposition de portrait en attente, pour son propriétaire ; None sinon."""
        with Session(self.engine) as session:
            _, _, source = self._state_owned(session, character_id, principal, 'characters:state')
            if source != 'player':
                raise PermissionError('Forbidden')
            row = session.get(Proposal, proposal_id)
            if (row is None or row.character_id != character_id or row.status != 'pending'
                    or row.change.get('kind') != 'portrait'):
                return None
            if not row.change.get('asset'):
                raise VersionConflict('Portrait not ready')
            return row.change['asset']

    @staticmethod
    def note_view(row):
        return {'id': row.id, 'character_id': row.character_id, 'author_source': row.author_source,
                'title': row.title, 'body': row.body, 'visibility': row.visibility,
                'created_at': row.created_at.isoformat()}

    def add_note(self, principal, character_id, value):
        request_hash = self._digest({'kind': 'note', **value.model_dump()})
        with Session(self.engine) as session:
            _, actor, source = self._gm(session, character_id, principal)
            previous = session.exec(select(CharacterNote).where(CharacterNote.character_id == character_id,
                                                                CharacterNote.operation_id == value.operation_id)).first()
            if previous:
                if previous.author_sub != actor or previous.request_sha256 != request_hash:
                    raise VersionConflict('Conflicting operation')
                return self.note_view(previous)
            row = CharacterNote(id='note/' + str(uuid4()), character_id=character_id, author_sub=actor,
                                author_source=source, operation_id=value.operation_id,
                                request_sha256=request_hash, title=value.title, body=value.body,
                                visibility=value.visibility)
            session.add(row)
            session.commit()
            session.refresh(row)
            return self.note_view(row)

    def notes(self, principal, character_id, request_id, *, limit=50, offset=0):
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            permission = self.permission(character, principal, request_id) if character else None
            if permission is None:
                raise LookupError('Not found')
            query = select(CharacterNote).where(CharacterNote.character_id == character_id)
            if permission != 'full':
                # Other campaign players only read what the GM shared with the whole party.
                query = query.where(CharacterNote.visibility == 'party')
            rows = session.exec(query.order_by(CharacterNote.created_at, CharacterNote.id)).all()
            return {'items': [self.note_view(row) for row in rows[offset:offset + limit]],
                    'total': len(rows), 'limit': limit, 'offset': offset}

    def roll(self, principal, character_id, value, request_id, *, randbelow=None):
        from .checks import check_bonus
        actor = principal.get('sub') if isinstance(principal, dict) else None
        request_hash = self._digest({'kind': 'roll', 'character': character_id, **value.digest_body()})
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            permission = self.permission(character, principal, request_id) if character else None
            if permission is None:
                raise LookupError('Not found')
            if permission != 'full':
                raise PermissionError('Forbidden')
            previous = session.exec(select(RollReceipt).where(RollReceipt.actor_sub == actor,
                                                              RollReceipt.operation_id == value.operation_id)).first()
            if previous:
                if previous.request_sha256 != request_hash:
                    raise VersionConflict('Conflicting operation')
                return deepcopy(previous.result)
            text_only(character)
            bonus = check_bonus(character, self.combat_catalog(character), value.check)
            if bonus['bonus'] is None:
                raise UnsupportedMechanics(bonus['unavailable'])
            count = 1 if value.roll_mode == 'normal' else 2
            if value.mode == 'manual':
                dice = value.dice or [value.natural]
            else:
                dice = [(randbelow or secrets.randbelow)(20) + 1 for _ in range(count)]
            natural = min(dice) if value.roll_mode == 'disadvantage' else max(dice)
            result = {'id': 'roll/' + str(uuid4()), 'character_id': character_id, 'check': value.check,
                      'mode': value.mode, 'roll_mode': value.roll_mode, 'dice': dice, 'die': 'd20',
                      **d20_total(natural, bonus['bonus']),
                      'character_version': character.version, 'sources': bonus['sources'],
                      'license': bonus['license'], 'attribution': bonus['attribution']}
            session.add(RollReceipt(id=result['id'], character_id=character_id, actor_sub=actor,
                                    operation_id=value.operation_id, request_sha256=request_hash, result=result))
            session.commit()
            return deepcopy(result)
