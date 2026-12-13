# Butin et inventaire de groupe (lots 0, 3 et 4)

CDC « Butin, inventaire de groupe et commerce » v1.0 (validé le 02/12/2026), exigences BU-1 à BU-3, BU-10 à BU-14,
et, pour le commerce (lot 4), bourses et échanges de BU-16. L'écran de partage (lot 1) et l'étal du marchand (lot 4,
prix, marchandage, stock) sont dans rpg-table ; le marchand préparé est dans rpg-codex.

## Sources de vérité

- **Moteur de règles** (rpg-rules, paquet de résolution 1.6.0) : capacité de charge, paliers et Vitesse imposée
  (action `encumbrance`), identification (action `identify_item`), nom, poids et prix d'un objet du SRD
  (`rules:equipment/<slug>`). Aucun barème n'est recopié ici.
- **Poids de l'inventaire de la fiche** : catalogue de mécanique épinglé de la fiche (`weight_lb`).
- Un objet hors SRD (butin du MJ) porte le poids et le prix que le MJ lui donne.

## Données

- `partyitem` : objet du groupe. `holder` = `party` (sac commun), `character/<uuid>` (porté) ou `loot/<uuid>` (butin
  pas encore pris). Nom, description, quantité, poids unitaire, prix par monnaie, `ref` SRD, `identified`,
  `properties` (cachées tant que l'objet est inconnu), `identified_by` / `identified_method` / `identified_at`.
- `partystash` : porteur du sac commun (personnage ou monture et sa capacité) et caisse commune (montant par monnaie).
- `characterpurse` : bourse d'un personnage en jeu (montant par monnaie). Tant qu'elle n'a pas bougé, elle vaut la
  richesse de départ de la création (`currency_cp`, en po, pa et pc comme sur la fiche).
- `loot` : butin d'une rencontre ou d'un lieu (`source_ref` codex), pièces, statut `prepared`, `found` ou `shared`.
- `inventorymovement` : journal (qui, quoi, quand) de chaque prise, dépôt, partage, mouvement de caisse,
  changement de porteur, identification et usage. Idempotent par `operation_id` dans la campagne : la même
  opération rejoue la réponse, d'autres paramètres donnent 409 `operation_conflict`.

## Règles

- Un joueur prend dans le sac commun ou dans un butin **trouvé**, et ne déplace que vers le sac commun ou son
  personnage ; il ne prend pas un objet porté par un autre (409 `item_taken`). Le MJ (humain, ou le service
  `gm-agents`) prépare, révèle et déplace tout.
- Prendre une partie d'une pile la scinde. Les écritures sont sérialisées et relisent l'objet dans la transaction
  qui écrit : de deux réclamations simultanées, une seule réussit ; rien n'est perdu ni dupliqué.
- Partager un butin trouvé envoie ce qui reste au sac commun et les pièces à la caisse. La caisse ne descend
  jamais sous zéro (409 `insufficient_funds`). `character_id` dit pour qui la caisse paie ; avec `transfer: true`,
  l'argent passe par la bourse du personnage (lot 4) : ce qu'il prend (montant négatif, part de butin versée par la
  table) y arrive, ce qu'il dépose en sort (jamais sous zéro).
- Achat et vente chez un marchand (lot 4, BU-16) : `POST …/inventory/trades`, appelé par la table (étal), le MJ ou le
  MJ IA, au prix déjà fixé (`price_cp` : prix du moteur de règles, marchandé ou décidé par le marchand). `payer` est
  la caisse (`party`) ou la bourse d'un personnage. Les pièces données et la monnaie rendue viennent du moteur de
  règles (action `trade_payment`, paquet 1.7.0) ; bourse, objet et journal (`buy`, `sell` : objet, quantité, prix en
  pc, marchand, qui) changent ensemble sous le verrou, idempotents par `operation_id`. Un achat crée l'objet chez
  `to` (par défaut celui qui paie ; un objet du SRD prend nom, poids et prix du moteur). Une vente retire un objet du
  sac commun ou d'un personnage (tout ou `quantity`) ; `from_holder` (qui le tient d'après l'appelant) : s'il a bougé
  entre-temps, 409 `item_taken` ; un objet déjà vendu répond 404. Bourse insuffisante : 409
  `insufficient_funds` ; bourse changée entre le calcul et l'écriture : 409 `version_conflict`, rien ne bouge. Seuls
  les objets du groupe se vendent ici, pas l'équipement de départ de la fiche.
- Charge (BU-10) : ce que la fiche porte (son inventaire, plus les objets du groupe qu'elle tient, plus le sac
  commun si elle en est le porteur), envoyé au moteur avec la Force et l'espèce. La monture porteuse envoie sa
  capacité, lue dans le moteur de règles (`ref` = `rules:equipment/mule`…) ; une capacité saisie à la main est
  réservée au MJ. Un joueur ne désigne comme porteur que son propre personnage ou une monture du SRD.
  `GET /characters/{id}/load` donne palier et `speed_ft` (Vitesse au plus 5 au-delà de la capacité, 0 au-delà du
  double). Le porteur qui pose un objet dans le sac ou l'y reprend ne change pas de charge : pas de contrôle.
- Avertissement avant dépassement (BU-11) : si l'ajout fait monter d'un palier, la réponse est
  `{"applied": false, "warning": true, "encumbrance": …}` et rien ne bouge ; renvoyer avec
  `confirm_over_capacity: true` pour confirmer. Moteur indisponible : le mouvement passe, noté
  `encumbrance.status = unavailable` (jamais de blocage du tour).
- Objet inconnu (BU-12) : un joueur ne reçoit que nom, description, quantité et poids ; ni `properties`, ni prix,
  ni `ref`. Un objet inconnu porte toujours le nom choisi par le MJ, jamais celui du catalogue. Un butin préparé
  (et tout mouvement qui le touche) n'apparaît ni dans ses listes ni dans son journal ; ses objets répondent 404.
  Le MJ voit tout, y compris ce que tient une fiche archivée ou détachée.
- Identification (lot 3, BU-13) : `spell`, `study` (faits `short_rest_completed`, `physical_contact`),
  `arcana_check` (DD du MJ, ou `properties.identify_dc` ; jets passés en `rolls`), `merchant`. Le moteur tranche ;
  un joueur ne voit ni le DD ni le DD suggéré. Un joueur n'identifie que ce que tient son personnage ou le sac
  commun ; par le sort, *Identification* doit être préparé et, hors rituel (`ritual: true`), un emplacement de
  niveau 1 est dépensé sur la fiche (`expected_version`, idempotent par `operation_id`) ; les faits de l'étude
  qu'il déclare sont ignorés (seul le MJ les atteste). Le droit au rituel n'est pas vérifié ici. Le MJ peut confirmer lui-même (`gm_confirmed`, le marchand ou une
  règle proposée). L'objet garde qui l'a identifié et comment ; ses propriétés deviennent visibles de tous.
- Usage à l'aveugle (BU-14) : `properties.on_use = {"consumable": true, "effects": [...]}` ; seulement
  `outcome.damage` et `outcome.healing` (appliqués comme par `rules-effects`), vérifiés quand le MJ crée le butin.
  La version de la fiche (`expected_version`) est vérifiée d'abord (409 sans rien réserver) ; puis l'objet est
  réservé sous le verrou (dose consommée, usage noté) et les effets, désormais dus, s'appliquent un par un sur la
  version courante de la fiche (même si la table l'a modifiée entre-temps), chacun idempotent par un identifiant
  dérivé. Interrompus, ils restent dus : un renvoi avec le même `operation_id` les termine sans les doubler (la
  dose n'est jamais rendue). Deux usages concurrents d'une même dose ne s'appliquent jamais deux fois. Le
  joueur voit l'état de sa fiche, pas les propriétés ; son journal n'a pas le détail des effets.

## Rôles

| Action | Joueur | MJ humain | MJ IA (service) | Table (service) |
|---|---|---|---|---|
| Lire sac, caisse, butins trouvés, journal | oui (filtré) | oui (tout) | oui (tout) | oui (tout) |
| Préparer un butin | non (403) | oui | oui | non (403) |
| Révéler un butin préparé | non (403) | oui | oui | oui |
| Partager un butin trouvé, prendre, déposer | oui (son personnage) | oui | oui | oui |
| Caisse commune | oui | oui | oui | verser une part à un personnage (montant négatif, `character_id`, `transfer`) |
| Porteur du sac | son personnage ou une monture du SRD | oui | oui | non (403) |
| Identifier | objet de son personnage ou du sac | oui, et `gm_confirmed` | oui, et `gm_confirmed` | non (403) |
| Utiliser un objet | oui (objet que son personnage tient) | oui | oui | non (403) |
| Acheter, vendre chez un marchand | non (par l'étal de la table) | oui | oui | oui |

La table (`service/table`, jeton de service MJ de la campagne, portée `characters:state`) mène l'écran de partage du
butin (rpg-table, lot 1) : elle révèle le butin, attribue ce que les joueurs ont réclamé (dé en cas de conflit, BU-6),
partage le reste et verse les parts égales depuis la caisse (BU-5). Le journal note `actor_role = agent` et le
personnage concerné.

## REST

`{campaign}` est l'identifiant de campagne sans le préfixe `campaign/`.

- `GET /api/v1/campaigns/{campaign}/inventory` (characters:read)
- `POST /api/v1/campaigns/{campaign}/loot` ; `POST …/loot/{loot}/found` ; `POST …/loot/{loot}/share`
- `POST /api/v1/campaigns/{campaign}/inventory/moves` (`item_id`, `to`, `quantity`, `confirm_over_capacity`)
- `POST /api/v1/campaigns/{campaign}/purse` (`currency`, `amount` signé, `reason`)
- `PUT /api/v1/campaigns/{campaign}/inventory/carrier` (`kind` character, mount ou none)
- `POST /api/v1/campaigns/{campaign}/inventory/trades` (`side` buy ou sell, `payer`, `price_cp`, `merchant`,
  `merchant_ref`, `item` et `to` pour un achat, `item_id` et `quantity` pour une vente, `character_id`)
- `POST /api/v1/campaigns/{campaign}/party-items/{item}/identification`
- `POST /api/v1/campaigns/{campaign}/party-items/{item}/use`
- `GET /api/v1/characters/{id}/load`

MCP : `get_party_inventory`, `prepare_loot`, `set_loot_found`, `share_loot`, `move_party_item`,
`change_party_purse`, `set_bag_carrier`, `identify_party_item`, `use_party_item`, `get_character_load`,
`trade_with_merchant` (le pont MCP
appelle la REST, mêmes contrôles).

## Vérification

`tests/test_party_inventory.py` : filtrage par rôle (REST et MCP), sac, caisse et journal, réclamations
concurrentes et rejeu, encombrement et avertissement, moteur indisponible, identification, usage à l'aveugle,
achats et ventes (bourse, journal, rejeu, achats et ventes simultanés).
