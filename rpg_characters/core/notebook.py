"""Carnet du joueur, lot 0 (CDC Carnet du joueur CJ-1, CJ-6 à CJ-8, CJ-10, §9) : notes, carnet de groupe, partage,
recherche, brouillon enregistré côté serveur, documents du MJ et entrées automatiques du MJ IA.

Le carnet est privé par défaut : une entrée privée n'est lue que par le joueur dont c'est le carnet, jamais par le MJ
humain, le MJ IA ou un autre joueur (404, comme une entrée qui n'existe pas). Le carnet de groupe ne contient que les
entrées partagées avec le groupe ; une entrée partagée avec un joueur n'apparaît que dans son carnet. Les rôles viennent
du hub à chaque appel (`Experience.role`) : un joueur exclu de la campagne perd aussitôt l'accès.
"""
from datetime import datetime, timezone
from threading import Lock
import unicodedata
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, model_validator
from rpg_kit.identity import require_scope
from sqlalchemy import UniqueConstraint, update
from sqlmodel import SQLModel, Field as SQLField, Session, select

from .character import Character, StrictModel
from .experience import digest
from .history import VersionConflict
from .schema import notebook_pin

CHARACTER = r'^character/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
CODEX = r'^codex:[a-z_]+/[a-z0-9]+(?:[-_][a-z0-9]+)*(?:#[a-z0-9]+(?:[-_][a-z0-9]+)*)?$'
MAP = r'^codex:map/[a-z0-9]+(?:[-_][a-z0-9]+)*$'
KINDS = ('note', 'npc', 'place', 'quest', 'item', 'document')
Kind = Literal['note', 'npc', 'place', 'quest', 'item', 'document']
Visibility = Literal['private', 'group', 'player']


def now():
    return datetime.now(timezone.utc)


def fold(text):
    """Texte comparable : sans accents ni casse (« Incendie » = « incendié » = « INCENDIE »)."""
    decomposed = unicodedata.normalize('NFKD', text)
    return ''.join(char for char in decomposed if not unicodedata.combining(char)).casefold()


class NotebookEntry(SQLModel, table=True):
    __table_args__ = (UniqueConstraint('author_sub', 'operation_id'), UniqueConstraint('character_id', 'campaign_ref', 'auto_key'))
    id: str = SQLField(primary_key=True)
    campaign_ref: str = SQLField(index=True)
    # Carnet où l'entrée vit : le personnage et son joueur (seul lecteur d'une entrée privée).
    character_id: str = SQLField(index=True)
    owner_sub: str = SQLField(index=True)
    author_sub: str
    author_role: str  # player | human_gm | agent
    kind: str
    title: str
    content: str = ''
    codex_ref: str | None = None
    source: str  # player | automatic | gm
    visibility: str = 'private'  # private | group | player
    shared_with: str | None = None  # character/<uuid> quand visibility = player
    shared_with_sub: str | None = SQLField(default=None, index=True)
    # Clé d'idempotence d'une entrée automatique (sa référence codex, par personnage et par campagne) ; nulle sinon,
    # donc jamais en collision.
    auto_key: str | None = None
    # Épingle posée sur une carte du codex (CDC Carte du monde MO-14, CJ-5) : la carte et la position en fractions de
    # l'image ; nulles pour une entrée sans épingle.
    pin_map: str | None = SQLField(default=None, index=True)
    pin_x: float | None = None
    pin_y: float | None = None
    operation_id: str | None = None
    request_sha256: str | None = None
    version: int = 1
    created_at: datetime = SQLField(default_factory=now)
    updated_at: datetime = SQLField(default_factory=now)


class NotebookDraft(SQLModel, table=True):
    # Une note en cours par carnet (entry_id = new) et une par entrée en cours de modification.
    id: str = SQLField(primary_key=True)
    character_id: str = SQLField(index=True)
    owner_sub: str
    entry_id: str | None = None
    kind: str = 'note'
    title: str = ''
    content: str = ''
    updated_at: datetime = SQLField(default_factory=now)


class Pin(StrictModel):
    map: str = Field(pattern=MAP, max_length=200)
    x: float = Field(ge=0, le=1)
    y: float = Field(ge=0, le=1)


class Sharing(StrictModel):
    visibility: Visibility = 'private'
    shared_with: str | None = Field(default=None, pattern=CHARACTER)

    @model_validator(mode='after')
    def target(self):
        if (self.visibility == 'player') != (self.shared_with is not None):
            raise ValueError('shared_with names the player character, only for visibility=player')
        return self


class NewEntry(Sharing):
    operation_id: str = Field(min_length=36, max_length=36)
    kind: Kind = 'note'
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(default='', max_length=20_000)
    codex_ref: str | None = Field(default=None, pattern=CODEX, max_length=200)
    pin: Pin | None = None  # épingle d'une carte : entrée de type « lieu » seulement
    # La note vient de la note en cours : son brouillon est effacé (une note écrite ailleurs ne l'efface pas).
    from_draft: bool = False

    @model_validator(mode='after')
    def canonical(self):
        if str(UUID(self.operation_id)) != self.operation_id:
            raise ValueError('Invalid operation')
        if self.pin is not None and self.kind != 'place':
            raise ValueError('A map pin is a place entry')
        return self


class EntryChange(StrictModel):
    expected_version: int = Field(ge=1)
    kind: Kind | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)
    content: str | None = Field(default=None, max_length=20_000)
    visibility: Visibility | None = None
    shared_with: str | None = Field(default=None, pattern=CHARACTER)
    from_draft: bool = False  # la modification vient du brouillon de cette entrée, qui est alors effacé

    @model_validator(mode='after')
    def target(self):
        if self.visibility is not None:
            Sharing(visibility=self.visibility, shared_with=self.shared_with)
        elif self.shared_with is not None:
            raise ValueError('shared_with goes with visibility=player')
        return self


class AutomaticEntry(StrictModel):
    """Entrée du MJ IA (lot 2) : seulement ce que le personnage sait (nom révélé, sinon sa description)."""
    kind: Literal['npc', 'place', 'quest', 'item']
    codex_ref: str = Field(pattern=CODEX, max_length=200)
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(default='', max_length=20_000)


class Draft(StrictModel):
    entry_id: str | None = Field(default=None, pattern=r'^notebook-entry/[0-9a-f-]{36}$')
    kind: Kind = 'note'
    title: str = Field(default='', max_length=200)
    content: str = Field(default='', max_length=20_000)


class Notebook:
    def __init__(self, engine, experience):
        self.engine, self.experience = engine, experience
        # Un seul processus : les écritures sont sérialisées et la version est comparée dans l'UPDATE.
        self.lock = Lock()
        SQLModel.metadata.create_all(engine, tables=[NotebookEntry.__table__, NotebookDraft.__table__])
        notebook_pin(engine)

    # ---- rôles ----
    def _role(self, principal, campaign_ref, request_id, scope):
        if 'relayed_by' in principal:
            # Humain relayé par la table (lot 1) : son jeton ne nous parvient pas, son rôle vient du hub seul.
            require_scope(principal, scope)
            role = {'player': 'player', 'gm': 'human_gm'}.get(
                self.experience.access.check(principal, campaign_ref, request_id))
            if role is None:
                raise LookupError('Not found')
        else:
            role = self.experience.role(principal, campaign_ref, request_id, scope)
        if scope != 'characters:read' and self.experience.access.check(principal, None, request_id) != 'active':
            raise PermissionError('Forbidden')
        return role

    def _character(self, session, character_id):
        character = session.get(Character, character_id)
        if character is None or character.archived_at is not None or character.campaign_ref is None:
            raise LookupError('Not found')
        return character

    def _owner(self, session, principal, character_id, request_id, scope):
        """Le joueur dont c'est le carnet ; tout autre appelant reçoit 404 (le carnet n'existe pas pour lui)."""
        character = self._character(session, character_id)
        role = self._role(principal, character.campaign_ref, request_id, scope)
        if role != 'player' or character.owner_sub != principal['sub']:
            raise LookupError('Not found')
        return character

    @staticmethod
    def readable(entry, principal, role):
        if entry.owner_sub == principal['sub'] and role == 'player':
            return True
        if entry.visibility == 'group':
            return True
        return entry.visibility == 'player' and role == 'player' and entry.shared_with_sub == principal['sub']

    @staticmethod
    def _in_campaign(campaign_ref):
        """Personnages encore dans la campagne : une entrée n'est partagée que tant que son personnage, et pour un
        partage avec un joueur celui qui la reçoit, y sont (détacher ou archiver le personnage reprend ses partages)."""
        return select(Character.id).where(Character.campaign_ref == campaign_ref,
                                          Character.archived_at.is_(None))  # type: ignore[union-attr]

    def _readable(self, session, principal, entry_id, request_id, scope='characters:read'):
        entry = session.get(NotebookEntry, entry_id)
        if entry is None:
            raise LookupError('Not found')
        role = self._role(principal, entry.campaign_ref, request_id, scope)
        if not self.readable(entry, principal, role):
            raise LookupError('Not found')
        if role != 'player' or entry.owner_sub != principal['sub']:
            present = set(session.exec(self._in_campaign(entry.campaign_ref)).all())
            if entry.character_id not in present or (entry.visibility == 'player' and entry.shared_with not in present):
                raise LookupError('Not found')
        return entry, role

    def _share_target(self, session, character, shared_with):
        if shared_with is None:
            return None
        target = session.get(Character, shared_with)
        if (target is None or target.archived_at is not None or target.campaign_ref != character.campaign_ref
                or target.id == character.id):
            raise ValueError('Unknown player character')
        return target.owner_sub

    # ---- vues ----
    @staticmethod
    def view(entry, principal):
        value = {'id': entry.id, 'campaign_ref': entry.campaign_ref, 'character_id': entry.character_id,
                 'kind': entry.kind, 'title': entry.title, 'content': entry.content, 'codex_ref': entry.codex_ref,
                 'source': entry.source, 'visibility': entry.visibility, 'version': entry.version,
                 'mine': entry.owner_sub == principal['sub'],
                 'created_at': entry.created_at.isoformat(), 'updated_at': entry.updated_at.isoformat()}
        if entry.pin_map is not None:
            value['pin'] = {'map': entry.pin_map, 'x': entry.pin_x, 'y': entry.pin_y}
        if entry.owner_sub == principal['sub']:
            value['shared_with'] = entry.shared_with
        return value

    @staticmethod
    def receipt(entry):
        """Réponse d'une écriture du MJ ou du MJ IA dans le carnet d'un joueur : ils ne le relisent pas."""
        return {'id': entry.id, 'character_id': entry.character_id, 'kind': entry.kind, 'source': entry.source,
                'codex_ref': entry.codex_ref, 'version': entry.version, 'created_at': entry.created_at.isoformat()}

    @staticmethod
    def search(entries, q, kind, pin_map=None):
        words = fold(q or '').split()
        return [entry for entry in entries if (kind is None or entry.kind == kind)
                and (pin_map is None or entry.pin_map == pin_map)
                and all(word in fold(entry.title + '\n' + entry.content) for word in words)]

    @staticmethod
    def page(items, limit, offset):
        return {'items': items[offset:offset + limit], 'total': len(items), 'limit': limit, 'offset': offset}

    # ---- lectures ----
    def personal(self, principal, character_id, request_id, *, q=None, kind=None, pin_map=None, limit=50, offset=0):
        """Carnet d'un joueur : ses entrées (privées ou partagées) et celles qu'un autre joueur lui a partagées."""
        with Session(self.engine) as session:
            character = self._owner(session, principal, character_id, request_id, 'characters:read')
            rows = session.exec(select(NotebookEntry).where(
                NotebookEntry.campaign_ref == character.campaign_ref,
                NotebookEntry.character_id.in_(self._in_campaign(character.campaign_ref)),  # type: ignore[attr-defined]
                ((NotebookEntry.character_id == character_id) & (NotebookEntry.owner_sub == principal['sub']))
                | ((NotebookEntry.visibility == 'player') & (NotebookEntry.shared_with == character_id)
                   & (NotebookEntry.shared_with_sub == principal['sub'])))
                .order_by(NotebookEntry.updated_at.desc(), NotebookEntry.id)).all()
            items = [self.view(entry, principal) for entry in self.search(rows, q, kind, pin_map)]
            return {'character_id': character_id, 'campaign_ref': character.campaign_ref,
                    **self.page(items, limit, offset)}

    def export(self, principal, character_id, request_id):
        """Tout le carnet du joueur pour son export PDF (PDF-3, PDF-4) : la lecture de `personal`, sans pagination.
        Un appelant qui n'est pas le joueur propriétaire reçoit 403 (404 si le personnage n'existe pas)."""
        with Session(self.engine) as session:
            character = self._character(session, character_id)
            name = character.name
        try:
            book = self.personal(principal, character_id, request_id, limit=10 ** 6)
        except LookupError:
            raise PermissionError('Forbidden') from None
        return {'character_name': name, **book}

    def group(self, principal, campaign_ref, request_id, *, q=None, kind=None, pin_map=None, limit=50, offset=0):
        """Carnet de groupe (CJ-7, CJ-12) : seulement les entrées partagées avec le groupe ; la requête ne lit
        aucune autre visibilité, si bien qu'aucune entrée privée ne peut en sortir."""
        self._role(principal, campaign_ref, request_id, 'characters:read')
        with Session(self.engine) as session:
            rows = session.exec(select(NotebookEntry).where(
                NotebookEntry.campaign_ref == campaign_ref, NotebookEntry.visibility == 'group',
                NotebookEntry.character_id.in_(self._in_campaign(campaign_ref)))  # type: ignore[attr-defined]
                                .order_by(NotebookEntry.updated_at.desc(), NotebookEntry.id)).all()
            items = [self.view(entry, principal) for entry in self.search(rows, q, kind, pin_map)]
            return {'campaign_ref': campaign_ref, **self.page(items, limit, offset)}

    def entry(self, principal, entry_id, request_id):
        with Session(self.engine) as session:
            entry, _ = self._readable(session, principal, entry_id, request_id)
            return self.view(entry, principal)

    # ---- écritures ----
    def create(self, principal, character_id, body: NewEntry, request_id):
        sha = digest({'character_id': character_id, **body.model_dump()})
        with self.lock, Session(self.engine) as session:
            character = self._character(session, character_id)
            role = self._role(principal, character.campaign_ref, request_id, 'characters:write')
            if role == 'player':
                if character.owner_sub != principal['sub']:
                    raise LookupError('Not found')
                source = 'player'
            else:
                # Le MJ remet un document dans le carnet du joueur (CJ-4) ; c'est le joueur qui le partage ensuite.
                if body.kind != 'document' or body.visibility != 'private':
                    raise PermissionError('Forbidden')
                source = 'gm'
            previous = session.exec(select(NotebookEntry).where(NotebookEntry.author_sub == principal['sub'],
                                                                NotebookEntry.operation_id == body.operation_id)).first()
            if previous is not None:
                if previous.request_sha256 != sha:
                    raise VersionConflict('Conflicting operation', 'operation_conflict')
                return self.view(previous, principal) if source == 'player' else self.receipt(previous)
            entry = NotebookEntry(id='notebook-entry/' + str(uuid4()), campaign_ref=character.campaign_ref,
                                  character_id=character_id, owner_sub=character.owner_sub,
                                  author_sub=principal['sub'], author_role=role, kind=body.kind, title=body.title,
                                  content=body.content, codex_ref=body.codex_ref, source=source,
                                  visibility=body.visibility, shared_with=body.shared_with,
                                  shared_with_sub=self._share_target(session, character, body.shared_with),
                                  pin_map=body.pin.map if body.pin else None, pin_x=body.pin.x if body.pin else None,
                                  pin_y=body.pin.y if body.pin else None,
                                  operation_id=body.operation_id, request_sha256=sha)
            session.add(entry)
            if source == 'player' and body.from_draft:
                self._clear_draft(session, character_id, None)
            session.commit()
            session.refresh(entry)
            return self.view(entry, principal) if source == 'player' else self.receipt(entry)

    def automatic(self, principal, character_id, body: AutomaticEntry, request_id):
        """Entrée automatique du MJ IA, idempotente par entité codex, par personnage et par campagne : un nouvel appel met à jour
        ce que le personnage sait (nom révélé, faits appris) ; un appel identique ne change rien."""
        with self.lock, Session(self.engine) as session:
            character = self._character(session, character_id)
            if self._role(principal, character.campaign_ref, request_id, 'characters:state') != 'agent':
                raise PermissionError('Forbidden')
            entry = session.exec(select(NotebookEntry).where(NotebookEntry.character_id == character_id,
                                                             NotebookEntry.campaign_ref == character.campaign_ref,
                                                             NotebookEntry.auto_key == body.codex_ref)).first()
            if entry is None:
                entry = NotebookEntry(id='notebook-entry/' + str(uuid4()), campaign_ref=character.campaign_ref,
                                      character_id=character_id, owner_sub=character.owner_sub,
                                      author_sub=principal['sub'], author_role='agent', kind=body.kind,
                                      title=body.title, content=body.content, codex_ref=body.codex_ref,
                                      source='automatic', auto_key=body.codex_ref)
                session.add(entry)
            elif (entry.kind, entry.title, entry.content) != (body.kind, body.title, body.content):
                entry.kind, entry.title, entry.content = body.kind, body.title, body.content
                entry.version += 1
                entry.updated_at = now()
                session.add(entry)
            session.commit()
            session.refresh(entry)
            return self.receipt(entry)

    def change(self, principal, entry_id, body: EntryChange, request_id):
        with self.lock, Session(self.engine) as session:
            entry, role = self._readable(session, principal, entry_id, request_id, 'characters:write')
            if role != 'player' or entry.owner_sub != principal['sub']:
                raise PermissionError('Forbidden')  # entrée du groupe d'un autre joueur : lisible, pas modifiable
            values = body.model_dump(exclude_none=True, exclude={'expected_version', 'shared_with', 'from_draft'})
            if entry.source != 'player' and {'kind', 'title', 'content'} & set(values):
                # Document du MJ, entrée automatique : le joueur les partage ou les supprime, sans les réécrire.
                raise PermissionError('Forbidden')
            if values.get('kind', 'place') != 'place' and entry.pin_map is not None:
                raise ValueError('A map pin is a place entry')  # l'épingle reste sur un lieu : la supprimer d'abord
            if body.visibility is not None:
                # Reprendre ou partager avec le groupe reste possible même si le personnage a quitté la campagne.
                values['shared_with'] = body.shared_with
                values['shared_with_sub'] = None if body.shared_with is None else self._share_target(
                    session, self._character(session, entry.character_id), body.shared_with)
            if not values:
                if entry.version != body.expected_version:
                    raise VersionConflict('Stale version')
                return self.view(entry, principal)
            result = session.exec(update(NotebookEntry).where(NotebookEntry.id == entry_id,  # type: ignore[arg-type]
                                                              NotebookEntry.version == body.expected_version)
                                  .values(**values, version=body.expected_version + 1, updated_at=now()))
            if result.rowcount != 1:
                raise VersionConflict('Stale version')
            if body.from_draft:
                self._clear_draft(session, entry.character_id, entry_id)
            session.commit()
            session.refresh(entry)
            return self.view(entry, principal)

    def delete(self, principal, entry_id, expected_version, request_id):
        with self.lock, Session(self.engine) as session:
            entry, role = self._readable(session, principal, entry_id, request_id, 'characters:write')
            if role != 'player' or entry.owner_sub != principal['sub']:
                raise PermissionError('Forbidden')
            if entry.version != expected_version:
                raise VersionConflict('Stale version')
            self._clear_draft(session, entry.character_id, entry_id)
            session.delete(entry)
            session.commit()
            return {'id': entry_id, 'deleted': True}

    # ---- brouillon (une note en cours n'est pas perdue en cas de coupure) ----
    @staticmethod
    def _draft_id(character_id, entry_id):
        return character_id + '|' + (entry_id or 'new')

    def _clear_draft(self, session, character_id, entry_id):
        draft = session.get(NotebookDraft, self._draft_id(character_id, entry_id))
        if draft is not None:
            session.delete(draft)

    @staticmethod
    def draft_view(draft):
        return {'entry_id': draft.entry_id, 'kind': draft.kind, 'title': draft.title, 'content': draft.content,
                'updated_at': draft.updated_at.isoformat()}

    def save_draft(self, principal, character_id, body: Draft, request_id):
        with self.lock, Session(self.engine) as session:
            self._owner(session, principal, character_id, request_id, 'characters:write')
            if body.entry_id is not None:
                entry = session.get(NotebookEntry, body.entry_id)
                if (entry is None or entry.owner_sub != principal['sub'] or entry.character_id != character_id
                        or entry.source != 'player'):
                    raise LookupError('Not found')
            key = self._draft_id(character_id, body.entry_id)
            draft = session.get(NotebookDraft, key) or NotebookDraft(id=key, character_id=character_id,
                                                                     owner_sub=principal['sub'],
                                                                     entry_id=body.entry_id)
            draft.kind, draft.title, draft.content, draft.updated_at = body.kind, body.title, body.content, now()
            session.add(draft)
            session.commit()
            session.refresh(draft)
            return self.draft_view(draft)

    def drafts(self, principal, character_id, request_id):
        with Session(self.engine) as session:
            self._owner(session, principal, character_id, request_id, 'characters:read')
            rows = session.exec(select(NotebookDraft).where(NotebookDraft.character_id == character_id,
                                                            NotebookDraft.owner_sub == principal['sub'])
                                .order_by(NotebookDraft.updated_at.desc())).all()
            return {'items': [self.draft_view(row) for row in rows]}

    def discard_draft(self, principal, character_id, entry_id, request_id):
        with self.lock, Session(self.engine) as session:
            self._owner(session, principal, character_id, request_id, 'characters:write')
            self._clear_draft(session, character_id, entry_id)
            session.commit()
            return {'entry_id': entry_id, 'deleted': True}
