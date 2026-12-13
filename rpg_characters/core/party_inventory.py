"""Butin et inventaire de groupe, lots 0, 3 et 4 (CDC Butin BU-1 à BU-3, BU-10 à BU-16) : sac commun, caisse commune,
bourses des personnages, butins, objets inconnus, identification, achats et ventes chez un marchand, journal.

Poids et prix d'un objet du SRD, capacité de charge, paliers d'encombrement et identification viennent du moteur de
règles (actions `encumbrance` et `identify_item`, paquet 1.6.0) ; rien n'est recopié ici. Les propriétés d'un objet
inconnu et les butins encore préparés restent côté serveur : la vue d'un joueur ne les contient jamais.
Chaque mouvement est noté au journal, idempotent par operation_id ; les écritures sont sérialisées et relisent
l'état dans la transaction qui écrit, si bien qu'un objet n'est jamais perdu ni dupliqué.
"""
from datetime import datetime, timezone
from threading import Lock
from typing import Literal
from uuid import UUID, uuid4

from pydantic import Field, model_validator
from rpg_kit.identity import require_scope
from sqlalchemy import Column, JSON, UniqueConstraint
from sqlmodel import SQLModel, Field as SQLField, Session, select

from .character import Character, StrictModel
from .experience import ExperienceRules, digest
from .history import VersionConflict
from .rules import RulesError

CHARACTER = r'^character/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
HOLDER = r'^(party|character/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})$'
CURRENCY = r'^[a-z]{2,8}$'
RULES_ITEM = r'^rules:(equipment|magic_item)/[a-z0-9]+(?:-[a-z0-9]+)*$'
SOURCE = r'^codex:[a-z_]+/[a-z0-9]+(?:[-_][a-z0-9]+)*(?:#[a-z0-9]+(?:[-_][a-z0-9]+)*)?$'
LEVELS = ('within', 'over_capacity', 'over_limit')


class InventoryRules(ExperienceRules):
    """Moteur de règles (REST) : résolution `encumbrance` et `identify_item`, objets du SRD."""

    def resolve(self, edition, body, request_id):
        return self._call('POST', f'/api/v1/editions/{edition}/resolve', request_id, body)['data']


class PartyItem(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    campaign_ref: str = SQLField(index=True)
    # party (sac commun), character/<uuid> (porté par un personnage) ou loot/<uuid> (butin pas encore pris).
    holder: str = SQLField(index=True)
    name: str
    description: str = ''
    quantity: int = 1
    weight_lb: float | None = None
    price: dict = SQLField(default_factory=dict, sa_column=Column(JSON, nullable=False))
    ref: str | None = None
    identified: bool = True
    # Propriétés d'un objet inconnu (BU-12) : jamais dans la vue d'un joueur avant identification.
    properties: dict = SQLField(default_factory=dict, sa_column=Column(JSON, nullable=False))
    identified_by: str | None = None
    identified_method: str | None = None
    identified_at: datetime | None = None
    version: int = 1


class PartyStash(SQLModel, table=True):
    campaign_ref: str = SQLField(primary_key=True)
    # Porteur du sac commun (BU-3) : un personnage, ou une monture avec sa capacité de charge.
    carrier: dict | None = SQLField(default=None, sa_column=Column(JSON, nullable=True))
    purse: dict = SQLField(default_factory=dict, sa_column=Column(JSON, nullable=False))


class CharacterPurse(SQLModel, table=True):
    # Bourse d'un personnage pendant la partie (lot 4) : partant de sa richesse de départ, elle reçoit sa part de la
    # caisse commune et paie ses achats.
    character_id: str = SQLField(primary_key=True)
    purse: dict = SQLField(default_factory=dict, sa_column=Column(JSON, nullable=False))


class Loot(SQLModel, table=True):
    id: str = SQLField(primary_key=True)
    campaign_ref: str = SQLField(index=True)
    title: str
    source_ref: str | None = None
    status: str  # prepared | found | shared
    coins: dict = SQLField(default_factory=dict, sa_column=Column(JSON, nullable=False))
    created_at: datetime = SQLField(default_factory=lambda: datetime.now(timezone.utc))


class InventoryMovement(SQLModel, table=True):
    __table_args__ = (UniqueConstraint('campaign_ref', 'operation_id'),)
    id: str = SQLField(primary_key=True)
    campaign_ref: str = SQLField(index=True)
    operation_id: str
    request_sha256: str
    kind: str  # loot_prepared | loot_found | loot_shared | move | purse | carrier | identify | use | buy | sell
    item_id: str | None = None
    item_name: str | None = None
    quantity: int | None = None
    from_holder: str | None = None
    to_holder: str | None = None
    currency: str | None = None
    amount: int | None = None
    detail: dict = SQLField(default_factory=dict, sa_column=Column(JSON, nullable=False))
    character_id: str | None = None
    actor_sub: str
    actor_role: str
    created_at: datetime = SQLField(default_factory=lambda: datetime.now(timezone.utc))


class Operation(StrictModel):
    operation_id: str = Field(min_length=36, max_length=36)

    @model_validator(mode='after')
    def canonical(self):
        if str(UUID(self.operation_id)) != self.operation_id:
            raise ValueError('Invalid operation')
        return self


class NewItem(StrictModel):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str = Field(default='', max_length=2000)
    quantity: int = Field(default=1, ge=1, le=10_000)
    weight_lb: float | None = Field(default=None, ge=0, le=100_000)
    price: dict[str, int] = Field(default_factory=dict, max_length=10)
    ref: str | None = Field(default=None, pattern=RULES_ITEM)
    identified: bool = True
    properties: dict = Field(default_factory=dict, max_length=50)

    @model_validator(mode='after')
    def named(self):
        if self.name is None and (self.ref is None or not self.identified):
            # Un objet inconnu porte le nom que le MJ montre aux joueurs, jamais celui du catalogue (BU-12).
            raise ValueError('An item needs a name or a rules reference; an unknown item needs a shown name')
        return self


class NewLoot(Operation):
    title: str = Field(min_length=1, max_length=200)
    source_ref: str | None = Field(default=None, pattern=SOURCE, max_length=200)
    status: Literal['prepared', 'found'] = 'prepared'
    items: list[NewItem] = Field(default_factory=list, max_length=100)
    coins: dict[str, int] = Field(default_factory=dict, max_length=10)


class Move(Operation):
    item_id: str = Field(pattern=r'^party-item/[0-9a-f-]{36}$')
    to: str = Field(pattern=HOLDER)
    quantity: int | None = Field(default=None, ge=1, le=10_000)
    expected_version: int | None = Field(default=None, ge=1)
    # Avertissement avant dépassement de capacité (BU-11) : sans confirmation, rien ne bouge.
    confirm_over_capacity: bool = False
    character_id: str | None = Field(default=None, pattern=CHARACTER)


class PurseChange(Operation):
    currency: str = Field(pattern=CURRENCY)
    amount: int = Field(ge=-10_000_000, le=10_000_000)
    reason: str = Field(default='', max_length=300)
    character_id: str | None = Field(default=None, pattern=CHARACTER)
    # Lot 4 : l'argent passe entre la caisse et la bourse du personnage (part versée, dépôt). Sans lui, character_id
    # dit seulement pour qui la caisse paie (l'auberge…), comme avant.
    transfer: bool = False

    @model_validator(mode='after')
    def nonzero(self):
        if self.amount == 0:
            raise ValueError('Amount must not be zero')
        if self.transfer and self.character_id is None:
            raise ValueError('A transfer needs the character')
        return self


class Trade(Operation):
    """Achat ou vente chez un marchand (BU-16), au prix déjà fixé par la table (moteur de règles, marchandage, MJ)."""
    side: Literal['buy', 'sell']
    # Qui paie ou encaisse : la caisse commune (party) ou la bourse d'un personnage.
    payer: str = Field(pattern=HOLDER)
    price_cp: int = Field(ge=0, le=1_000_000_000)
    merchant: str = Field(min_length=1, max_length=200)
    merchant_ref: str | None = Field(default=None, pattern=SOURCE, max_length=200)
    # Achat : l'objet acheté et qui le reçoit (par défaut celui qui paie). Vente : l'objet du groupe vendu.
    item: NewItem | None = None
    to: str | None = Field(default=None, pattern=HOLDER)
    item_id: str | None = Field(default=None, pattern=r'^party-item/[0-9a-f-]{36}$')
    quantity: int | None = Field(default=None, ge=1, le=10_000)
    # Vente : qui tient l'objet d'après l'appelant ; s'il a bougé entre-temps, 409 item_taken et rien n'est vendu.
    from_holder: str | None = Field(default=None, pattern=HOLDER)
    character_id: str | None = Field(default=None, pattern=CHARACTER)

    @model_validator(mode='after')
    def complete(self):
        if self.side == 'buy' and (self.item is None or self.item_id is not None or self.from_holder is not None):
            raise ValueError('A purchase needs the bought item')
        if self.side == 'sell' and (self.item_id is None or self.item is not None or self.to is not None):
            raise ValueError('A sale needs the sold party item')
        return self


class Carrier(Operation):
    kind: Literal['character', 'mount', 'none']
    character_id: str | None = Field(default=None, pattern=CHARACTER)
    name: str | None = Field(default=None, min_length=1, max_length=120)
    # Monture du SRD (rules:equipment/mule…) : capacité lue dans le moteur de règles. Une capacité saisie à la main
    # (monture hors SRD) est réservée au MJ.
    ref: str | None = Field(default=None, pattern=r'^rules:equipment/[a-z0-9]+(?:-[a-z0-9]+)*$')
    carrying_capacity_lb: float | None = Field(default=None, ge=0, le=1_000_000)

    @model_validator(mode='after')
    def complete(self):
        if self.kind == 'character' and self.character_id is None:
            raise ValueError('A character carrier needs character_id')
        if self.kind == 'mount' and (self.ref is None) == (self.carrying_capacity_lb is None):
            raise ValueError('A mount needs either a rules reference or a carrying capacity')
        if self.kind == 'mount' and self.ref is None and self.name is None:
            raise ValueError('A custom mount needs a name')
        return self


class Identify(Operation):
    method: Literal['spell', 'study', 'arcana_check', 'merchant']
    character_id: str | None = Field(default=None, pattern=CHARACTER)
    facts: dict[str, bool] = Field(default_factory=dict, max_length=10)
    rolls: list[dict] = Field(default_factory=list, max_length=10)
    dc: int | None = Field(default=None, ge=1, le=40)
    # Le MJ tranche (marchand, règle proposée) : il identifie directement l'objet.
    gm_confirmed: bool = False
    # Sort lancé par un joueur : en rituel, ou avec un emplacement de niveau 1 dépensé sur la fiche (expected_version).
    ritual: bool = False
    expected_version: int | None = Field(default=None, ge=1)


class Use(Operation):
    character_id: str = Field(pattern=CHARACTER)
    expected_version: int = Field(ge=1)


def holder_label(holder, names):
    return names.get(holder, holder)


class PartyInventory:
    def __init__(self, engine, experience, rules, catalog):
        """`experience` donne les rôles de la campagne, `rules` la résolution du moteur, `catalog` les objets du SRD.
        Les méthodes qui lisent ou modifient une fiche reçoivent `sheet` : extrait de fiche pour le moteur et
        application des effets d'un objet utilisé (mêmes contrôles que rules-context et rules-effects)."""
        self.engine, self.experience, self.rules, self.catalog = engine, experience, rules, catalog
        self.lock = Lock()
        SQLModel.metadata.create_all(engine, tables=[PartyItem.__table__, PartyStash.__table__, Loot.__table__,
                                                     InventoryMovement.__table__, CharacterPurse.__table__])

    # ---- rôles ----
    def _read_role(self, principal, campaign_ref, request_id):
        return self.experience.role(principal, campaign_ref, request_id, 'characters:read')

    def _write_role(self, principal, campaign_ref, request_id, gm=False, table=False):
        if table and principal['token_use'] == 'service' and principal['sub'] == 'service/table':
            # La table partage un butin au nom du MJ (lot 1) : révéler, attribuer, partager, verser les parts.
            require_scope(principal, 'characters:state')
            if (principal['campaigns'].get(campaign_ref) != 'gm'
                    or self.experience.access.check(principal, campaign_ref, request_id) != 'gm'):
                raise LookupError('Not found')
            role = 'agent'
        else:
            role = self.experience.role(principal, campaign_ref, request_id, 'characters:state')
        if self.experience.access.check(principal, None, request_id) != 'active':
            raise PermissionError('Forbidden')
        if gm and role == 'player':
            raise PermissionError('Forbidden')
        return role

    @staticmethod
    def _own(session, principal, role, campaign_ref, character_id):
        """Personnage de la campagne ; un joueur n'agit qu'avec le sien."""
        character = session.get(Character, character_id) if character_id else None
        if character is None or character.campaign_ref != campaign_ref or character.archived_at is not None:
            raise ValueError('Unknown character')
        if role == 'player' and character.owner_sub != principal['sub']:
            raise PermissionError('Forbidden')
        return character

    # ---- lecture ----
    def item_view(self, item, role, names):
        value = item.model_dump(mode='json', exclude={'campaign_ref', 'properties', 'identified_by', 'version'})
        value['version'] = item.version
        value['holder_name'] = holder_label(item.holder, names)
        if item.identified or role != 'player':
            value['properties'] = item.properties
            value['identified_by'] = item.identified_by
        else:
            # Objet inconnu (BU-12) : le joueur ne voit que le nom, la description, la quantité et le poids.
            for key in ('price', 'ref', 'identified_method', 'identified_at'):
                value.pop(key, None)
        return value

    def overview(self, principal, campaign_ref, request_id, lang='en'):
        role = self._read_role(principal, campaign_ref, request_id)
        with Session(self.engine) as session:
            party = self.experience._party(session, campaign_ref)
            names = {character.id: character.name for character in party}
            party_ids = set(names)
            stash = session.get(PartyStash, campaign_ref) or PartyStash(campaign_ref=campaign_ref)
            loots = session.exec(select(Loot).where(Loot.campaign_ref == campaign_ref).order_by(Loot.created_at)).all()
            if role == 'player':
                loots = [loot for loot in loots if loot.status != 'prepared']
            visible = {'party', *names, *(loot.id for loot in loots)}
            everything = session.exec(select(PartyItem).where(PartyItem.campaign_ref == campaign_ref)
                                      .order_by(PartyItem.name, PartyItem.id)).all()
            # Le MJ voit tout, y compris ce que tient une fiche archivée ou détachée de la campagne.
            items = [item for item in everything if role != 'player' or item.holder in visible]
            for item in items:
                if item.holder.startswith('character/') and item.holder not in names:
                    character = session.get(Character, item.holder)
                    names[item.holder] = character.name if character else item.holder
            prepared = {loot.id for loot in session.exec(select(Loot).where(Loot.campaign_ref == campaign_ref,
                                                                            Loot.status == 'prepared')).all()}
            secret = prepared | {item.id for item in everything if item.holder in prepared}
            purses = {cid: self._purse(session, cid) for cid in party_ids}
            statement = select(InventoryMovement).where(InventoryMovement.campaign_ref == campaign_ref)
            movements = session.exec(statement.order_by(InventoryMovement.created_at.desc()).limit(100)).all()
        by_holder = {}
        for item in items:
            by_holder.setdefault(item.holder, []).append(self.item_view(item, role, names))
        return {
            'campaign_ref': campaign_ref, 'viewer_role': role,
            'stash': {'carrier': stash.carrier, 'items': by_holder.get('party', []),
                      'weight_lb': round(sum((item.weight_lb or 0) * item.quantity for item in items
                                             if item.holder == 'party'), 2)},
            'purse': stash.purse,
            'characters': [{'id': cid, 'name': name, 'items': by_holder.get(cid, []), 'purse': purses.get(cid, {})}
                           for cid, name in names.items() if role != 'player' or cid in party_ids],
            'loots': [{**loot.model_dump(mode='json', exclude={'campaign_ref'}), 'items': by_holder.get(loot.id, [])}
                      for loot in loots],
            # Un butin préparé reste caché aux joueurs, jusque dans le journal.
            'journal': [self.movement_view(movement, role) for movement in movements
                        if not (role == 'player' and (movement.kind == 'loot_prepared' or {
                            movement.item_id, movement.from_holder, movement.to_holder} & secret))],
        }

    @staticmethod
    def movement_view(movement, role):
        hidden = {'request_sha256', 'operation_id', 'campaign_ref'}
        if role == 'player':
            # Ni identifiant du MJ, ni effets cachés d'un objet utilisé à l'aveugle.
            hidden |= {'actor_sub', 'detail'}
        return movement.model_dump(mode='json', exclude=hidden)

    # ---- journal ----
    def _replay(self, session, campaign_ref, operation_id, sha):
        existing = session.exec(select(InventoryMovement).where(InventoryMovement.campaign_ref == campaign_ref,
                                                                InventoryMovement.operation_id == operation_id)).first()
        if existing is not None and existing.request_sha256 != sha:
            raise VersionConflict('Operation reused', 'operation_conflict')
        return existing

    @staticmethod
    def _log(session, campaign_ref, body, sha, principal, role, kind, **fields):
        movement = InventoryMovement(id='inventory-movement/' + str(uuid4()), campaign_ref=campaign_ref,
                                     operation_id=body.operation_id, request_sha256=sha, kind=kind,
                                     actor_sub=principal['sub'], actor_role=role, **fields)
        session.add(movement)
        return movement

    # ---- butin (BU-1, BU-12) ----
    def _rules_item(self, edition, item, request_id, lang):
        """Objet du SRD : nom, poids et prix lus dans le moteur de règles, jamais saisis à la main."""
        typ, slug = item.ref.removeprefix('rules:').split('/')
        entity = self.catalog.get(edition, lang, typ=typ, slug=slug, request_id=request_id)['data']
        data = entity.get('data') or {}
        cost = data.get('cost') or {}
        name = entity.get('name')
        name = name.get(lang) or name.get('en') if isinstance(name, dict) else name
        return {'name': item.name or name or slug, 'weight_lb': data.get('weight_lb'),
                'price': {cost['unit']: cost['amount']} if isinstance(cost.get('amount'), (int, float))
                and isinstance(cost.get('unit'), str) else {}}

    def create_loot(self, principal, campaign_ref, body: NewLoot, request_id, lang='en'):
        role = self._write_role(principal, campaign_ref, request_id, gm=True)
        sha = digest(body.model_dump(mode='json'))
        with Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            if existing is not None:
                return self._loot(session, existing.item_id, role)
            party = self.experience._party(session, campaign_ref)
        edition = party[0].edition_id if party else None
        resolved = []
        for item in body.items:
            if item.ref and edition is None:
                raise ValueError('No character to read the rules edition from')
            resolved.append(self._rules_item(edition, item, request_id, lang) if item.ref else {})
        loot = Loot(id='loot/' + str(uuid4()), campaign_ref=campaign_ref, title=body.title,
                    source_ref=body.source_ref, status=body.status, coins=body.coins)
        with self.lock, Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            if existing is not None:
                return self._loot(session, existing.item_id, role)
            session.add(loot)
            for item, rules in zip(body.items, resolved):
                session.add(PartyItem(id='party-item/' + str(uuid4()), campaign_ref=campaign_ref, holder=loot.id,
                                      name=rules.get('name') or item.name, description=item.description,
                                      quantity=item.quantity,
                                      weight_lb=rules['weight_lb'] if item.ref else item.weight_lb,
                                      price=rules['price'] if item.ref else item.price, ref=item.ref,
                                      identified=item.identified, properties=item.properties))
            self._log(session, campaign_ref, body, sha, principal, role,
                      'loot_prepared' if body.status == 'prepared' else 'loot_found', item_id=loot.id,
                      item_name=body.title, detail={'source_ref': body.source_ref})
            session.commit()
            return self._loot(session, loot.id, role)

    def _loot(self, session, loot_id, role):
        loot = session.get(Loot, loot_id)
        items = session.exec(select(PartyItem).where(PartyItem.holder == loot_id).order_by(PartyItem.name, PartyItem.id)).all()
        return {**loot.model_dump(mode='json', exclude={'campaign_ref'}),
                'items': [self.item_view(item, role, {}) for item in items]}

    def loot_status(self, principal, campaign_ref, loot_id, status, body: Operation, request_id):
        """`found` : le MJ révèle un butin préparé. `shared` : tout ce qui reste va au sac commun et à la caisse."""
        role = self._write_role(principal, campaign_ref, request_id, gm=status == 'found', table=True)
        sha = digest({'loot': loot_id, 'status': status, **body.model_dump(mode='json')})
        with self.lock, Session(self.engine) as session:
            loot = session.get(Loot, loot_id)
            if loot is None or loot.campaign_ref != campaign_ref or role == 'player' and loot.status == 'prepared':
                raise LookupError('Not found')
            if self._replay(session, campaign_ref, body.operation_id, sha) is not None:
                return self._loot(session, loot_id, role)
            allowed = {'found': ('prepared',), 'shared': ('found',)}[status]
            if loot.status not in allowed:
                raise VersionConflict('Loot is ' + loot.status, 'version_conflict')
            moved = []
            if status == 'shared':
                for item in session.exec(select(PartyItem).where(PartyItem.holder == loot_id)).all():
                    item.holder, item.version = 'party', item.version + 1
                    session.add(item)
                    moved.append({'item_id': item.id, 'name': item.name, 'quantity': item.quantity})
                stash = self._stash(session, campaign_ref)
                purse = dict(stash.purse)
                for currency, amount in loot.coins.items():
                    purse[currency] = purse.get(currency, 0) + amount
                stash.purse = purse
                session.add(stash)
            loot.status = status
            session.add(loot)
            self._log(session, campaign_ref, body, sha, principal, role, 'loot_' + status, item_id=loot_id,
                      item_name=loot.title, from_holder=loot_id, to_holder='party' if status == 'shared' else None,
                      detail={'items': moved, 'coins': loot.coins if status == 'shared' else {}})
            session.commit()
            return self._loot(session, loot_id, role)

    @staticmethod
    def _stash(session, campaign_ref):
        return session.get(PartyStash, campaign_ref) or PartyStash(campaign_ref=campaign_ref)

    # ---- encombrement (BU-3, BU-10, BU-11) ----
    def _carried(self, session, holder):
        return sum((item.weight_lb or 0) * item.quantity
                   for item in session.exec(select(PartyItem).where(PartyItem.holder == holder)).all())

    @staticmethod
    def _creature(sheet, character):
        """Extrait de fiche pour le moteur (Force, espèce, maîtrises) et poids de l'inventaire de la fiche."""
        context = sheet.context(character.id)
        return {**(context.get('creature') or {}), 'id': character.id}, context['inventory_weight_lb'], context['edition_id']

    def _load(self, sheet, session, campaign_ref, holder):
        """Créature qui porte `holder` et sa charge actuelle ; None si personne ne porte le sac commun."""
        stash = self._stash(session, campaign_ref)
        if holder == 'party':
            carrier = stash.carrier
            if not carrier:
                return None
            if carrier['kind'] == 'mount':
                party = self.experience._party(session, campaign_ref)
                if not party:
                    return None
                creature = {'id': 'mount', 'kind': 'object', 'name': carrier['name'],
                            'carrying_capacity_lb': carrier['carrying_capacity_lb']}
                return creature, self._carried(session, 'party'), party[0].edition_id
            holder = carrier['character_id']
        character = session.get(Character, holder)
        if character is None:
            return None
        creature, own, edition = self._creature(sheet, character)
        load = own + self._carried(session, holder)
        if stash.carrier and stash.carrier.get('character_id') == holder:
            load += self._carried(session, 'party')
        return creature, load, edition

    def _encumbrance(self, creature, load, edition, request_id, adding=None):
        action = {'kind': 'encumbrance', 'target': creature['id'], 'load_lb': round(load, 2)}
        if adding is not None:
            action['adding_lb'] = round(adding, 2)
        result = self.rules.resolve(edition, {'context': {'phase': 'out_of_combat', 'creatures': [creature]},
                                              'action': action}, request_id)
        if result.get('outcome') != 'effects':
            return {'status': 'unavailable', 'reason': (result.get('referral') or {}).get('reason')}
        outcome = next(effect for effect in result['effects'] if effect['brick'] == 'outcome.encumbrance')
        # Vitesse au plus `max` au-delà de la capacité, fixée (`set`) à 0 au-delà du double.
        speed = next((effect.get('max', effect.get('set')) for effect in result['effects']
                      if effect['brick'] == 'effect.speed'), None)
        return {key: outcome[key] for key in outcome if key not in ('brick', 'creature', 'rules')} | {
            'speed_ft': speed, 'catalog': result.get('catalog')}

    def load(self, principal, character_id, request_id, sheet):
        """Charge d'un personnage (ce qu'il porte, plus le sac commun s'il en est le porteur) et ses effets."""
        with Session(self.engine) as session:
            character = session.get(Character, character_id)
            if character is None or character.campaign_ref is None:
                raise LookupError('Not found')
            self._read_role(principal, character.campaign_ref, request_id)
            loaded = self._load(sheet, session, character.campaign_ref, character_id)
        if loaded is None:
            raise LookupError('Not found')
        creature, load, edition = loaded
        return {'character_id': character_id, **self._encumbrance(creature, load, edition, request_id)}

    # ---- mouvements (BU-1, BU-2) ----
    @staticmethod
    def _may_take(session, principal, role, item):
        """Un joueur prend dans le sac commun, dans un butin trouvé ou chez son propre personnage."""
        if role != 'player':
            return True
        source = item.holder
        if source == 'party':
            return True
        if source.startswith('loot/'):
            loot = session.get(Loot, source)
            return loot is not None and loot.status == 'found'
        owner = session.get(Character, source) if source.startswith('character/') else None
        return owner is not None and owner.owner_sub == principal['sub']

    def move(self, principal, campaign_ref, body: Move, request_id, sheet):
        """Prendre, déposer ou donner un objet. Un joueur prend dans le sac commun ou un butin trouvé, et ne
        déplace que vers le sac commun ou son personnage ; le MJ déplace tout."""
        role = self._write_role(principal, campaign_ref, request_id, table=True)
        sha = digest(body.model_dump(mode='json', exclude={'confirm_over_capacity'}))
        with Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            if existing is not None:
                return {'applied': True, 'movement': self.movement_view(existing, role)}
            item = self._held(session, campaign_ref, body.item_id, role)
            if body.to != 'party':
                self._own(session, principal, role, campaign_ref, body.to)
            if body.character_id:
                self._own(session, principal, role, campaign_ref, body.character_id)
            if not self._may_take(session, principal, role, item):
                raise VersionConflict('Item already taken', 'item_taken')
            quantity = body.quantity or item.quantity
            weight = (item.weight_lb or 0) * quantity
            carrier = (self._stash(session, campaign_ref).carrier or {}).get('character_id')
            if (body.to == 'party' and item.holder == carrier) or (item.holder == 'party' and body.to == carrier):
                weight = 0  # Le porteur du sac pose ou reprend un objet : sa charge ne change pas.
            check = None
            try:
                loaded = self._load(sheet, session, campaign_ref, body.to) if weight else None
                if loaded is not None:
                    creature, load, edition = loaded
                    check = self._encumbrance(creature, load, edition, request_id, adding=weight)
            except RulesError:
                # Moteur indisponible : le mouvement ne bloque pas la partie, il est noté sans contrôle de charge.
                check = {'status': 'unavailable', 'reason': 'service_unavailable'}
        if check and check.get('warning') and not body.confirm_over_capacity:
            return {'applied': False, 'warning': True, 'encumbrance': check}
        with self.lock, Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            if existing is not None:
                return {'applied': True, 'movement': self.movement_view(existing, role)}
            item = session.get(PartyItem, body.item_id)
            # Relu sous le verrou : déjà pris, déjà utilisé ou déplacé par un autre, la réclamation perdante est
            # refusée et rien n'est dupliqué.
            if item is None or not self._may_take(session, principal, role, item):
                raise VersionConflict('Item already taken', 'item_taken')
            if body.expected_version is not None and item.version != body.expected_version:
                raise VersionConflict('Item changed', 'version_conflict')
            source = item.holder
            if source == body.to:
                raise VersionConflict('Item already there', 'version_conflict')
            if quantity > item.quantity:
                raise VersionConflict('Not enough items left', 'item_taken')
            moved = item
            if quantity < item.quantity:
                item.quantity -= quantity
                moved = PartyItem(**item.model_dump(exclude={'id', 'quantity', 'version', 'holder'}),
                                  id='party-item/' + str(uuid4()), quantity=quantity, holder=body.to)
            else:
                item.holder = body.to
            item.version += 1
            session.add(item)
            session.add(moved)
            movement = self._log(session, campaign_ref, body, sha, principal, role, 'move', item_id=moved.id,
                                 item_name=item.name, quantity=quantity, from_holder=source, to_holder=body.to,
                                 character_id=body.character_id or (body.to if body.to != 'party' else None),
                                 detail={'encumbrance': check} if check else {})
            session.commit()
            session.refresh(movement)
            return {'applied': True, 'movement': self.movement_view(movement, role),
                    **({'encumbrance': check} if check else {})}

    def purse(self, principal, campaign_ref, body: PurseChange, request_id):
        """Caisse commune (BU-2) : un montant par monnaie, jamais négatif."""
        role = self._write_role(principal, campaign_ref, request_id, table=True)
        if principal['sub'] == 'service/table' and (body.amount > 0 or not body.character_id):
            raise PermissionError('Forbidden')  # la table ne fait que verser une part de butin à un personnage
        sha = digest(body.model_dump(mode='json'))
        with self.lock, Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            if existing is None:
                stash = self._stash(session, campaign_ref)
                stash.purse = self._credit(stash.purse, {body.currency: body.amount})
                session.add(stash)
                if body.character_id:
                    self._own(session, principal, role, campaign_ref, body.character_id)
                if body.transfer:
                    # Le personnage reçoit ce qu'il prend dans la caisse et paie ce qu'il y dépose (lot 4).
                    self._set_purse(session, body.character_id,
                                    self._credit(self._purse(session, body.character_id), {body.currency: -body.amount}))
                existing = self._log(session, campaign_ref, body, sha, principal, role, 'purse',
                                     currency=body.currency, amount=body.amount, character_id=body.character_id,
                                     detail={'reason': body.reason, **({'transfer': True} if body.transfer else {})})
                session.commit()
                session.refresh(existing)
            return {'purse': self._stash(session, campaign_ref).purse, 'movement': self.movement_view(existing, role)}

    # ---- bourses et commerce (lot 4, BU-16) ----
    @staticmethod
    def _credit(purse, change):
        """Ajoute ou retire des pièces ; jamais sous zéro (409 insufficient_funds)."""
        purse = dict(purse)
        for currency, amount in change.items():
            total = purse.get(currency, 0) + amount
            if total < 0:
                raise VersionConflict('Not enough money', 'insufficient_funds')
            purse[currency] = total
        return purse

    @staticmethod
    def _purse(session, character_id):
        row = session.get(CharacterPurse, character_id)
        if row is not None:
            return dict(row.purse)
        # Pas encore de mouvement : la richesse de départ de la création, découpée comme sur la fiche.
        character = session.get(Character, character_id)
        cp = ((character.data.get('creation') or {}).get('equipment') or {}).get('currency_cp') if character else None
        coins = {'gp': cp // 100, 'sp': cp % 100 // 10, 'cp': cp % 10} if isinstance(cp, int) else {}
        return {currency: amount for currency, amount in coins.items() if amount}

    @staticmethod
    def _set_purse(session, character_id, purse):
        row = session.get(CharacterPurse, character_id) or CharacterPurse(character_id=character_id)
        row.purse = purse
        session.add(row)

    def _wallet(self, session, campaign_ref, payer):
        return dict(self._stash(session, campaign_ref).purse) if payer == 'party' else self._purse(session, payer)

    def _pay(self, session, campaign_ref, payer, change):
        if payer == 'party':
            stash = self._stash(session, campaign_ref)
            stash.purse = self._credit(stash.purse, change)
            session.add(stash)
        else:
            self._set_purse(session, payer, self._credit(self._purse(session, payer), change))

    def trade(self, principal, campaign_ref, body: Trade, request_id, lang='en'):
        """Achat ou vente chez un marchand (BU-16), au prix fixé par la table ou le MJ. Les pièces à donner ou à
        recevoir viennent du moteur de règles (`trade_payment`). Bourse, objet et journal changent ensemble sous le
        verrou, idempotents par operation_id : ni objet ni pièce n'est perdu ou dupliqué. Si la bourse a changé
        entre le calcul et l'écriture, 409 version_conflict et rien ne bouge (la table renvoie)."""
        role = self._write_role(principal, campaign_ref, request_id, gm=True, table=True)
        sha = digest(body.model_dump(mode='json'))
        to = body.to or body.payer
        with Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            if existing is not None:
                return self._receipt(session, campaign_ref, existing, role)
            for holder in {body.payer, to, body.character_id} - {None, 'party'}:
                self._own(session, principal, role, campaign_ref, holder)
            if body.side == 'sell':
                item = self._held(session, campaign_ref, body.item_id, role)
                if (item.holder.startswith('loot/') or (body.quantity or item.quantity) > item.quantity
                        or body.from_holder not in (None, item.holder)):
                    raise VersionConflict('Item not held by the party', 'item_taken')
            wallet = self._wallet(session, campaign_ref, body.payer)
        edition = self._edition(campaign_ref)
        bought = self._rules_item(edition, body.item, request_id, lang) if body.side == 'buy' and body.item.ref else {}
        action = {'kind': 'trade_payment', 'side': body.side, 'price_cp': body.price_cp,
                  **({'purse': wallet} if body.side == 'buy' else {})}
        result = self.rules.resolve(edition, {'context': {'phase': 'out_of_combat',
                                                          'creatures': [{'id': 'merchant', 'kind': 'npc'}]},
                                              'action': action}, request_id)
        payment = next((effect for effect in result.get('effects', [])
                        if effect.get('brick') == 'outcome.trade_payment'), None)
        if payment is None:
            raise RulesError()
        if not payment['affordable']:
            raise VersionConflict('Not enough money', 'insufficient_funds')
        with self.lock, Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            if existing is not None:
                return self._receipt(session, campaign_ref, existing, role)
            if body.side == 'buy':
                if self._wallet(session, campaign_ref, body.payer) != wallet:
                    raise VersionConflict('Purse changed', 'version_conflict')
                change = {currency: -amount for currency, amount in payment['pay'].items()}
                for currency, amount in payment['change'].items():
                    change[currency] = change.get(currency, 0) + amount
                item = body.item
                moved = PartyItem(id='party-item/' + str(uuid4()), campaign_ref=campaign_ref, holder=to,
                                  name=bought.get('name') or item.name, description=item.description,
                                  quantity=item.quantity, weight_lb=bought['weight_lb'] if item.ref else item.weight_lb,
                                  price=bought['price'] if item.ref else item.price, ref=item.ref,
                                  identified=item.identified, properties=item.properties)
                session.add(moved)
                source, quantity = None, item.quantity
            else:
                item = session.get(PartyItem, body.item_id)
                quantity = body.quantity or (item.quantity if item else 0)
                # Relu sous le verrou : déjà vendu, pris ou utilisé par un autre, la vente perdante est refusée.
                if (item is None or item.holder.startswith('loot/') or quantity > item.quantity
                        or body.from_holder not in (None, item.holder)):
                    raise VersionConflict('Item not held by the party', 'item_taken')
                change = dict(payment['change'])
                source = item.holder
                moved = item
                if quantity < item.quantity:
                    item.quantity -= quantity
                    item.version += 1
                    session.add(item)
                else:
                    session.delete(item)
            self._pay(session, campaign_ref, body.payer, change)
            movement = self._log(session, campaign_ref, body, sha, principal, role, body.side, item_id=moved.id,
                                 item_name=moved.name, quantity=quantity, from_holder=source,
                                 to_holder=to if body.side == 'buy' else None,
                                 character_id=body.character_id or (body.payer if body.payer != 'party' else None),
                                 amount=body.price_cp, currency='cp',
                                 detail={'merchant': body.merchant, 'merchant_ref': body.merchant_ref,
                                         'payer': body.payer, 'pay': payment['pay'], 'change': payment['change']})
            session.commit()
            session.refresh(movement)
            return self._receipt(session, campaign_ref, movement, role)

    def _receipt(self, session, campaign_ref, movement, role):
        payer = movement.detail.get('payer')
        item = session.get(PartyItem, movement.item_id) if movement.kind == 'buy' else None
        return {'applied': True, 'movement': self.movement_view(movement, role),
                'purse': self._wallet(session, campaign_ref, payer),
                **({'item': self.item_view(item, role, {})} if item is not None else {})}

    def carrier(self, principal, campaign_ref, body: Carrier, request_id, lang='en'):
        """Porteur du sac commun (BU-3) : sa charge compte le poids du sac. Un joueur désigne son propre personnage
        ou une monture du SRD ; une capacité saisie à la main est réservée au MJ."""
        role = self._write_role(principal, campaign_ref, request_id)
        if body.kind == 'mount' and body.ref is None and role == 'player':
            raise PermissionError('Forbidden')
        sha = digest(body.model_dump(mode='json'))
        mount = None
        if body.kind == 'mount' and body.ref is not None:
            typ, slug = body.ref.removeprefix('rules:').split('/')
            entity = self.catalog.get(self._edition(campaign_ref), lang, typ=typ, slug=slug,
                                      request_id=request_id)['data']
            capacity = (entity.get('data') or {}).get('carrying_capacity_lb')
            if not isinstance(capacity, (int, float)):
                raise ValueError('Not a mount')
            name = entity.get('name')
            name = (name.get(lang) or name.get('en')) if isinstance(name, dict) else name
            mount = {'kind': 'mount', 'ref': body.ref, 'name': body.name or name or slug,
                     'carrying_capacity_lb': capacity}
        with self.lock, Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            if existing is None:
                if body.kind == 'character':
                    character = self._own(session, principal, role, campaign_ref, body.character_id)
                    carrier = {'kind': 'character', 'character_id': character.id, 'name': character.name}
                elif body.kind == 'mount':
                    carrier = mount or {'kind': 'mount', 'name': body.name,
                                        'carrying_capacity_lb': body.carrying_capacity_lb}
                else:
                    carrier = None
                stash = self._stash(session, campaign_ref)
                stash.carrier = carrier
                session.add(stash)
                existing = self._log(session, campaign_ref, body, sha, principal, role, 'carrier',
                                     to_holder=(carrier or {}).get('character_id'), detail={'carrier': carrier})
                session.commit()
                session.refresh(existing)
            return {'carrier': self._stash(session, campaign_ref).carrier,
                    'movement': self.movement_view(existing, role)}

    # ---- identification (lot 3, BU-13) et usage à l'aveugle (BU-14) ----
    def _held(self, session, campaign_ref, item_id, role):
        item = session.get(PartyItem, item_id)
        if item is None or item.campaign_ref != campaign_ref:
            raise LookupError('Not found')
        if role == 'player' and item.holder.startswith('loot/'):
            loot = session.get(Loot, item.holder)
            if loot is None or loot.status == 'prepared':
                raise LookupError('Not found')
        return item

    def identify(self, principal, campaign_ref, item_id, body: Identify, request_id, sheet):
        """Un joueur identifie un objet que tient son personnage ou qui est dans le sac commun : par le sort
        (préparé, emplacement dépensé ou rituel) ou un test d'Arcanes ; l'étude et le marchand passent par le MJ."""
        role = self._write_role(principal, campaign_ref, request_id)
        if body.gm_confirmed and role == 'player':
            raise PermissionError('Forbidden')
        sha = digest({'item': item_id, **body.model_dump(mode='json')})
        with Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            item = self._held(session, campaign_ref, item_id, role)
            if existing is not None:
                return {'identified': item.identified, 'item': self.item_view(item, role, {})}
            character = (self._own(session, principal, role, campaign_ref, body.character_id)
                         if body.character_id or role == 'player' else None)
            if role == 'player' and item.holder not in ('party', character.id):
                raise PermissionError('Forbidden')
            if item.identified:
                return {'identified': True, 'item': self.item_view(item, role, {})}
        slot = None
        if not body.gm_confirmed:
            creatures = []
            if character is not None:
                creature, _, edition = self._creature(sheet, character)
                creatures.append(creature)
            else:
                edition = self._edition(campaign_ref)
            # Les faits de l'étude (repos court, contact) ne sont attestés que par le MJ.
            facts = {} if role == 'player' else body.facts
            action = {'kind': 'identify_item', 'method': body.method,
                      'rarity': item.properties.get('rarity') if isinstance(item.properties.get('rarity'), str) else None,
                      'facts': facts}
            if character is not None:
                action['user'] = character.id
            if role == 'player' and body.method == 'spell':
                if 'spell/identify' not in creatures[0].get('prepared_spells', []):
                    raise PermissionError('Identify is not prepared')
                if not body.ritual:
                    if body.expected_version is None:
                        raise ValueError('Casting with a spell slot needs the sheet expected_version')
                    slot = [{'brick': 'resource.spend', 'resource': 'spell_slot', 'slot_level': 1}]
            dc = body.dc if role != 'player' else None
            dc = dc or item.properties.get('identify_dc')
            if type(dc) is int:
                action['dc'] = dc
            request = {'context': {'phase': 'out_of_combat', 'creatures': creatures},
                       'action': {key: value for key, value in action.items() if value is not None}}
            if body.rolls:
                request['rolls'] = body.rolls
            result = self.rules.resolve(edition, request, request_id)
            outcome = next((effect for effect in result.get('effects', [])
                            if effect['brick'] == 'outcome.identification'), None)
            if outcome is None or not outcome['identified']:
                return self._pending(result, role)
        if slot:
            with Session(self.engine) as session:
                current = session.get(PartyItem, item_id)
                if current is None:
                    raise LookupError('Not found')
                if current.identified and self._replay(session, campaign_ref, body.operation_id, sha) is None:
                    # Identifié entre-temps par un autre : l'emplacement n'est pas dépensé pour rien.
                    return {'identified': True, 'item': self.item_view(current, role, {})}
            # Emplacement dépensé sur la fiche, idempotent par operation_id : un renvoi ne le dépense pas deux fois.
            sheet.apply(character.id, slot, body.operation_id, body.expected_version)
        with self.lock, Session(self.engine) as session:
            item = session.get(PartyItem, item_id)
            if item is None:
                raise LookupError('Not found')
            if self._replay(session, campaign_ref, body.operation_id, sha) is None:
                if not item.identified:
                    item.identified = True
                    item.identified_by = character.id if character is not None else principal['sub']
                    item.identified_method = body.method
                    item.identified_at = datetime.now(timezone.utc)
                    item.version += 1
                    session.add(item)
                self._log(session, campaign_ref, body, sha, principal, role, 'identify', item_id=item.id,
                          item_name=item.name, character_id=character.id if character is not None else None,
                          detail={'method': body.method, 'gm_confirmed': body.gm_confirmed, 'ritual': body.ritual})
                session.commit()
                session.refresh(item)
            return {'identified': True, 'item': self.item_view(item, role, {})}

    @staticmethod
    def _pending(result, role):
        """Pas encore identifié : jet à faire, renvoi au MJ ou échec. Un joueur ne voit ni le DD ni le DD suggéré."""
        value = {'identified': False, 'outcome': result.get('outcome')}
        if result.get('outcome') == 'roll_required':
            value['rolls'] = [{key: roll[key] for key in roll if role != 'player' or key != 'target'}
                              for roll in result.get('rolls', [])]
        if result.get('outcome') == 'gm_referral':
            referral = result.get('referral') or {}
            value['referral'] = referral if role != 'player' else {'reason': referral.get('reason')}
        return value

    def _edition(self, campaign_ref):
        with Session(self.engine) as session:
            party = self.experience._party(session, campaign_ref)
        if not party:
            raise ValueError('No character to read the rules edition from')
        return party[0].edition_id

    @staticmethod
    def _on_use(item):
        on_use = item.properties.get('on_use') if isinstance(item.properties.get('on_use'), dict) else {}
        effects = on_use.get('effects') if isinstance(on_use.get('effects'), list) else []
        return effects, bool(on_use.get('consumable'))

    def use(self, principal, campaign_ref, item_id, body: Use, request_id, sheet):
        """Utiliser un objet, même inconnu (BU-14) : ses effets cachés s'appliquent à la fiche sans être montrés.
        La version de la fiche est vérifiée d'abord ; puis l'objet est réservé (dose consommée, usage noté) sous le
        verrou avant que la fiche change : deux usages concurrents d'une même dose ne s'appliquent jamais deux fois.
        Les effets (dégâts ou soins seulement) sont alors dus : appliqués un par un sur la version courante de la
        fiche, idempotents par identifiant dérivé ; si leur application est interrompue, l'usage reste noté et un
        renvoi avec le même operation_id la termine sans rien doubler."""
        role = self._write_role(principal, campaign_ref, request_id)
        sha = digest({'item': item_id, **body.model_dump(mode='json')})
        with self.lock, Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            if existing is None:
                item = self._held(session, campaign_ref, item_id, role)
                character = self._own(session, principal, role, campaign_ref, body.character_id)
                if character.version != body.expected_version:
                    raise VersionConflict('Character changed', 'version_conflict')
                if item.holder != character.id:
                    raise VersionConflict('The character does not hold this item', 'item_taken')
                effects, consumable = self._on_use(item)
                if consumable:
                    item.quantity -= 1
                    item.version += 1
                    if item.quantity <= 0:
                        session.delete(item)
                    else:
                        session.add(item)
                existing = self._log(session, campaign_ref, body, sha, principal, role, 'use', item_id=item_id,
                                     item_name=item.name, quantity=1, from_holder=character.id,
                                     character_id=character.id,
                                     detail={'effects': effects, 'consumed': consumable})
                session.commit()
                session.refresh(existing)
            effects = existing.detail.get('effects') or []
        # Réservé : les effets sont dus, même si la fiche a changé depuis (dégâts de la table…).
        applied = sheet.apply_owed(existing.character_id, effects, body.operation_id) if effects else None
        return {'used': True, 'movement': self.movement_view(existing, role),
                'character': {'version': applied['version'], 'state': applied.get('state')} if applied else None,
                'effects_applied': bool(effects)}
