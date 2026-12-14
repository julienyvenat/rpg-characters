"""REST du butin et de l'inventaire de groupe (CDC Butin, lots 0 et 3) : sac commun, caisse, butins, journal,
charge transportée, identification et usage des objets."""
from typing import Literal
from uuid import UUID, uuid5

from fastapi import Depends, HTTPException, Path, Request
from sqlmodel import Session, select

from rpg_characters.core.auth import read_principal
from rpg_characters.core.character import Character
from rpg_characters.core.history import Revision, VersionConflict
from rpg_characters.core.party_inventory import (Carrier, Identify, InventoryRules, Move, NewLoot, Operation,
                                                 PartyInventory, PurseChange, Trade, Use)
from rpg_characters.core.rules_context import get_resolution, inventory_weight, rules_context

CAMPAIGN = Path(pattern=r'^[a-z0-9]+(?:-[a-z0-9]+)*$', max_length=64)


class Sheet:
    """Fiche vue par le butin, pour une requête : extrait pour le moteur et effets d'un objet utilisé."""

    def __init__(self, repository, rules, apply_effects, request, principal, lang):
        self.repository, self.rules, self.apply_effects = repository, rules, apply_effects
        self.request, self.principal, self.lang = request, principal, lang

    def context(self, character_id):
        # Lecture interne, après le contrôle de campagne : la charge du porteur du sac commun concerne tout le groupe.
        with Session(self.repository.engine) as session:
            character = session.get(Character, character_id)
        catalog = self.repository.combat_catalog(character)
        resolution = get_resolution(self.rules, character.edition_id, request_id=self.request.state.request_id)
        value = rules_context(character, catalog, resolution)
        value['inventory_weight_lb'] = inventory_weight(character, catalog)
        return value

    def apply(self, character_id, effects, operation_id, expected_version):
        return self.apply_effects(self.request, self.principal, UUID(character_id.removeprefix('character/')),
                                  {'operation_id': operation_id, 'expected_version': expected_version,
                                   'effects': effects, 'confirmed': True}, self.lang)

    def apply_owed(self, character_id, effects, operation_id):
        """Effets d'un objet déjà réservé : ils sont dus quoi qu'il arrive à la fiche entre-temps. Chacun est une
        opération à part (identifiant dérivé) : déjà écrit, il est rejoué avec la version d'origine ; sinon il part
        de la version courante, relue si la table a écrit entre-temps. Rien n'est jamais appliqué deux fois."""
        ident = UUID(character_id.removeprefix('character/'))
        result = None
        for index, effect in enumerate(effects):
            step = str(uuid5(UUID(operation_id), str(index)))
            written = str(uuid5(UUID(step), '0'))  # identifiant de l'opération de fiche (voir apply_effects)
            for attempt in range(5):
                with Session(self.repository.engine) as session:
                    revision = session.exec(select(Revision).where(Revision.character_id == character_id,
                                                                   Revision.operation_id == written)).first()
                    character = session.get(Character, character_id)
                    if revision is None and (character is None or character.archived_at is not None):
                        raise LookupError('Not found')
                    version = revision.version - 1 if revision else character.version
                try:
                    result = self.apply_effects(self.request, self.principal, ident,
                                                {'operation_id': step, 'expected_version': version,
                                                 'effects': [effect], 'confirmed': True}, self.lang)
                    break
                except VersionConflict:
                    if revision is not None or attempt == 4:
                        raise
        return result


def register_party_inventory(app, settings, repository, rules, apply_effects, check_effects, inventory_rules=None,
                             *, mutation):
    inventory = PartyInventory(repository.engine, app.state.experience, inventory_rules or InventoryRules(settings),
                               rules)
    app.state.party_inventory = inventory

    def ref(campaign):
        return 'campaign/' + campaign

    def sheet(request, principal, lang):
        return Sheet(repository, rules, apply_effects, request, principal, lang)

    @app.get('/api/v1/campaigns/{campaign}/inventory',
             description='Sac commun, caisse commune, butins trouvés, objets portés et journal des mouvements (BU-1, '
                         'BU-2). Un joueur ne voit ni les butins préparés ni les propriétés d’un objet inconnu (BU-12).')
    def overview(request: Request, campaign: str = CAMPAIGN, lang: Literal['en', 'fr'] = 'en',
                 principal=Depends(read_principal)):
        return inventory.overview(principal, ref(campaign), request.state.request_id, lang)

    @app.post('/api/v1/campaigns/{campaign}/loot', status_code=201,
              description='MJ : préparer (prepared) ou poser (found) un butin de rencontre ou de lieu. Un objet du SRD '
                          '(ref rules:equipment/…) prend nom, poids et prix du moteur de règles ; un objet inconnu '
                          '(identified=false) garde ses propriétés côté serveur.')
    def create_loot(request: Request, body: NewLoot, campaign: str = CAMPAIGN, lang: Literal['en', 'fr'] = 'en',
                    principal=Depends(mutation)):
        for item in body.items:
            effects = (item.properties.get('on_use') or {}).get('effects') if isinstance(
                item.properties.get('on_use'), dict) else None
            if effects is not None:
                # Dégâts ou soins seulement : ils ne peuvent pas échouer durablement après la réservation de l'objet.
                if not isinstance(effects, list) or any(not isinstance(effect, dict) or effect.get('brick') not in (
                        'outcome.damage', 'outcome.healing') for effect in effects):
                    raise HTTPException(422)
                check_effects(effects)
        return inventory.create_loot(principal, ref(campaign), body, request.state.request_id, lang)

    @app.post('/api/v1/campaigns/{campaign}/loot/{loot}/found',
              description='MJ : le butin préparé est trouvé ; il devient visible des joueurs.')
    def found(request: Request, loot: UUID, body: Operation, campaign: str = CAMPAIGN, principal=Depends(mutation)):
        return inventory.loot_status(principal, ref(campaign), 'loot/' + str(loot), 'found', body,
                                     request.state.request_id)

    @app.post('/api/v1/campaigns/{campaign}/loot/{loot}/share',
              description='Partager un butin trouvé : ce qui reste va au sac commun, les pièces à la caisse commune.')
    def share(request: Request, loot: UUID, body: Operation, campaign: str = CAMPAIGN, principal=Depends(mutation)):
        return inventory.loot_status(principal, ref(campaign), 'loot/' + str(loot), 'shared', body,
                                     request.state.request_id)

    @app.post('/api/v1/campaigns/{campaign}/inventory/moves',
              description='Prendre, déposer ou donner un objet (to = party ou character/<uuid>), en tout ou en partie. '
                          'Si l’ajout fait dépasser un palier de charge, rien ne bouge sans confirm_over_capacity '
                          '(BU-11). Deux réclamations du même objet : une seule réussit (409 item_taken).')
    def move(request: Request, body: Move, campaign: str = CAMPAIGN, lang: Literal['en', 'fr'] = 'en',
             principal=Depends(mutation)):
        return inventory.move(principal, ref(campaign), body, request.state.request_id, sheet(request, principal, lang))

    @app.post('/api/v1/campaigns/{campaign}/purse',
              description='Caisse commune (BU-2) : ajouter (amount > 0) ou retirer (amount < 0) un montant d’une monnaie.')
    def purse(request: Request, body: PurseChange, campaign: str = CAMPAIGN, principal=Depends(mutation)):
        return inventory.purse(principal, ref(campaign), body, request.state.request_id)

    @app.post('/api/v1/campaigns/{campaign}/inventory/trades',
              description='MJ, MJ IA ou table : achat ou vente chez un marchand (BU-16), payé depuis la caisse commune '
                          'ou la bourse d’un personnage, au prix déjà fixé. Pièces et monnaie viennent du moteur de '
                          'règles ; bourse, objet et journal changent ensemble (409 insufficient_funds, item_taken).')
    def trade(request: Request, body: Trade, campaign: str = CAMPAIGN, lang: Literal['en', 'fr'] = 'en',
              principal=Depends(mutation)):
        return inventory.trade(principal, ref(campaign), body, request.state.request_id, lang)

    @app.put('/api/v1/campaigns/{campaign}/inventory/carrier',
             description='Porteur du sac commun (BU-3) : son personnage, une monture du SRD (ref rules:equipment/…, capacité lue '
                         'dans le moteur de règles) ou, pour le MJ, une monture de capacité donnée.')
    def carrier(request: Request, body: Carrier, campaign: str = CAMPAIGN, lang: Literal['en', 'fr'] = 'en',
                principal=Depends(mutation)):
        return inventory.carrier(principal, ref(campaign), body, request.state.request_id, lang)

    @app.post('/api/v1/campaigns/{campaign}/party-items/{item}/identification',
              description='Identifier un objet inconnu (BU-13) : sort Identification, étude pendant un repos court, '
                          'test d’Arcanes (rolls) ou marchand ; le moteur de règles tranche, le MJ peut confirmer '
                          '(gm_confirmed). L’objet garde qui l’a identifié.')
    def identify(request: Request, item: UUID, body: Identify, campaign: str = CAMPAIGN,
                 lang: Literal['en', 'fr'] = 'en', principal=Depends(mutation)):
        return inventory.identify(principal, ref(campaign), 'party-item/' + str(item), body, request.state.request_id,
                                  sheet(request, principal, lang))

    @app.post('/api/v1/campaigns/{campaign}/party-items/{item}/use',
              description='Utiliser un objet porté, même inconnu (BU-14) : ses effets s’appliquent à la fiche sans que '
                          'ses propriétés soient montrées.')
    def use(request: Request, item: UUID, body: Use, campaign: str = CAMPAIGN, lang: Literal['en', 'fr'] = 'en',
            principal=Depends(mutation)):
        return inventory.use(principal, ref(campaign), 'party-item/' + str(item), body, request.state.request_id,
                             sheet(request, principal, lang))

    @app.get('/api/v1/characters/{ident}/load',
             description='Charge transportée d’un personnage (BU-10) : poids porté, capacité, palier et Vitesse '
                         'imposée, calculés par le moteur de règles.')
    def load(request: Request, ident: UUID, lang: Literal['en', 'fr'] = 'en', principal=Depends(read_principal)):
        return inventory.load(principal, 'character/' + str(ident), request.state.request_id,
                              sheet(request, principal, lang))
