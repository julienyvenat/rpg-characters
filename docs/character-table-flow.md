# Flux de table : propositions du MJ, informations d'histoire, jets

Lot 2 JDR 4.0 (CDC du 23/11/2026, FP-6 à FP-9). Code : `core/table_flow.py`.

## Propositions du MJ (FP-7)

Le MJ de la campagne (MJ humain ou service MJ, scope `characters:state`, rôle
revérifié auprès du hub) propose une modification ; rien ne change sur la fiche
tant que le joueur propriétaire n'a pas décidé.

```http
POST /api/v1/characters/{id}/proposals
{"operation_id": "<uuid>", "change": {"kind": "damage", "amount": 3}, "message": "Le gobelin te frappe."}
```

`change` est une opération d'état sans `expected_version` ni `operation_id` :
`damage`/`heal`/`temporary_hp` (`amount`), `add_condition`/`remove_condition`
(`ref`), `add_item`/`remove_item` (`ref` équipement, `quantity`). Un objet donné
par le MJ n'arrive dans l'inventaire que par ce flux (l'ajout direct reste refusé).
En campagne, l'inventaire n'est sinon modifié que par octroi/transfert audités
(`/inventory/grants`, `/inventory/transfers`) : une proposition d'objet acceptée
par le propriétaire est la seule autre voie ; elle reste limitée aux objets libres
du catalogue rules (ni `codex:item/*`, ni objet marqué) et écrit, dans la même
transaction, une ligne `ItemAudit` dont la raison est l'identifiant de la proposition.
Même `operation_id` et même contenu : même proposition (201) ; contenu différent : 409.

`GET /api/v1/characters/{id}/proposals?status=pending` : propriétaire et MJ.

```http
POST /api/v1/characters/{id}/proposals/{proposal_uuid}/decision
{"operation_id": "<uuid>", "decision": "accept", "expected_version": 7}
```

- `accept` (version requise) : le changement est appliqué comme une opération
  d'état ordinaire du joueur (journal `state:<kind>`), **dans la même transaction**
  que la clôture de la proposition. Version périmée (409) ou opération invalide
  (422) : rien n'est appliqué, la proposition reste en attente.
- `already_done` (« Déjà fait ») : le joueur a déjà modifié sa fiche lui-même ; la
  proposition est close sans rien appliquer.
- `reject` : refusée, rien n'est appliqué.

Rejouer la même décision avec le même `operation_id` renvoie la proposition close
sans réappliquer ; toute autre décision sur une proposition close donne 409. Le
MJ ne peut pas décider à la place du joueur (403). MCP : `propose_change`,
`list_proposals`, `decide_proposal`.

## Informations d'histoire (FP-6)

`POST /api/v1/characters/{id}/notes` (MJ, `characters:state`) :
`{"operation_id", "title" ≤ 200, "body" ≤ 8000, "visibility": "private"|"party"}`,
idempotent comme ci-dessus. `GET .../notes` : propriétaire et MJ lisent tout ;
les autres joueurs de la campagne ne lisent que `party`. L'interface marque
`private` en violet avec cadenas. MCP : `add_character_note`, `list_character_notes`.

## Jets de d20 (FP-8)

```http
POST /api/v1/characters/{id}/rolls
{"operation_id": "<uuid>", "check": "skill/athletics", "mode": "manual", "natural": 14}
```

`check` : `ability/<a>`, `save/<a>`, `skill/<compétence>`, `initiative`. `mode`
`auto` : le serveur tire le d20 (`secrets`) ; `manual` : `natural` (1..20) est la
face du vrai dé, obligatoire et interdite en mode auto. `roll_mode`
(`normal` par défaut, `advantage`, `disadvantage`, CDC Jets en un clic, JU-4) :
avec avantage ou désavantage, le serveur tire deux d20 en mode auto, et le
joueur tape les deux faces dans `dice` (exactement deux, 1..20) en mode manual,
à la place de `natural` ; le plus haut ou le plus bas est gardé. Un dé impossible
est refusé (422, JU-8). Le modificateur est celui de `check-bonus`, toujours
ajouté par le serveur (jamais fourni par le client) ; s'il est indisponible, le
jet est refusé (422). Réponse : `dice`, `natural` (dé gardé), `modifier`,
`total`, `mode`, `roll_mode`, version et sources. Un test ou une sauvegarde n'a
pas de critique (SRD 5.2.1, comme dans rpg-rules) : plus de champ `crit`. Lecture
complète requise (propriétaire ou MJ). Un même `operation_id` restitue le même
jet sans relancer ; une requête différente donne 409. MCP : `roll_check`.

Compétences : table SRD 5.2.1 compétence→caractéristique (`SKILL_ABILITIES`),
épinglée par `CHECK_RULES_SHA256` et publiée à l'identique par rpg-rules
(`GET /api/v1/editions/dnd5e-srd-5.2.1/check-rules`). Maîtrise et expertise
viennent de la progression, Touche-à-tout (barde) et les ordres Thaumaturge /
Magicien du catalogue épinglé ; états et dons non modélisés rendent le
modificateur indisponible, comme pour les autres checks.

## Jets disponibles de la fiche (CDC Jets en un clic, lot 1, JU-1)

```http
GET /api/v1/characters/{id}/roll-options?lang=fr
```

Ce que la fiche lance en un geste, pour les boutons de la table (lecture
complète : propriétaire ou MJ ; MCP `list_roll_options`) :

- `checks[]` : `{check, ability, bonus, unavailable, label}`, les mêmes que `check-bonuses`
  (`ability` : caractéristique du test, `null` pour l'initiative). `label` est le nom du jet dans la langue
  demandée, lu dans le module de règles de l'édition du personnage (facette `abilities_skills`, et
  `resolution` pour « Jet de sauvegarde · Force ») : la table l'affiche à la place de sa propre table de
  noms. `null` pour l'initiative (le module n'en nomme pas) et quand rpg-rules ne répond pas ;
- `attacks[]`, `kind: "weapon"` pour chaque arme de l'inventaire : `id`
  (`weapon:<ref>[#instance]`), `ref`, `name` (libellé du catalogue dans la
  langue demandée), `equipped`, `weapon_type`, `ability`, `range`
  (`{normal, long}` d'une arme à distance ou de lancer, sinon `null`),
  `attack_bonus` et `damage` (`[{dice, bonus, damage_type}]`). Le bonus part du
  test de caractéristique (`check-bonus`, donc épuisement et effets non
  modélisés compris) : Force, Dextérité pour une arme à distance, la meilleure
  des deux pour une arme de finesse ; plus la maîtrise si la catégorie d'arme
  est dans `weapon_proficiencies` de la classe de départ, plus
  `ranged_weapon_attack_bonus` d'un style de combat (Archerie) pour une arme à
  distance. Les dégâts ajoutent le modificateur de la caractéristique. Un personnage
  multiclassé reçoit `unavailable: unsupported_multiclass_weapon_training` (maîtrises
  d'arme du multiclassage non modélisées) ;
- `attacks[]`, `kind: "spell"` pour chaque classe d'incanteur
  (`rules.spellcasting.class_ability`) : `id` (`spell_attack:<classe>`),
  `class`, `ability`, `attack_bonus` (`attack_base` + maîtrise + test de la
  caractéristique).

Tout vient du catalogue épinglé ; un effet non modélisé rend `attack_bonus`
`null` avec sa raison dans `unavailable`. La table envoie `attack_bonus` à
rpg-rules comme `modifier` du lanceur, et `damage` tel quel : le moteur résout
le jet (avantage, critiques, dégâts).

Le mode de dés choisi dans l'interface est mémorisé par appareil (FP-9, cookie
`characters_dice_mode`). Les jets de session publiés à toute la table restent
ceux de rpg-table (`POST /api/v1/sessions/{id}/rolls`, mode saisi inclus).
