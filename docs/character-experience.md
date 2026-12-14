# XP et montée de niveau (lots 0 et 1)

CDC « XP et montée de niveau » v1.0 (validé le 02/12/2026), exigences XP-2 à XP-8.
Le lot 2 (assistant de montée de niveau) n'est pas couvert ici : la montée reste
`POST /api/v1/characters/{id}/level-up`.

## Sources de vérité

- **Barème** : rpg-rules (`progression-rules` pour les seuils, `encounter-xp` pour
  l'XP d'une rencontre ou d'une attribution à la main et la part de chacun,
  arrondie à l'inférieur). Aucun seuil ni barème n'est recopié ici.
- **Réglage de la campagne** : rpg-hub, `progression` de la campagne (`mode` xp ou
  milestones, `absents_included`, `hit_points`) et `gm_type`.
- **Présents à une séance** : rpg-hub `GET /api/v1/sessions/{id}/attendance`.

## Données

- `characterprogress` : XP du personnage et `pending_level` (montée en attente).
- `progressionaward` : journal des attributions (séance, raison ou titre, total,
  part, bénéficiaires présents ou absents, auteur, statut `applied`, `proposed`,
  `rejected` ou `cancelled`). Idempotent par `operation_id` dans la campagne ;
  les mêmes paramètres rejouent la réponse, d'autres donnent 409 `operation_conflict`.

## Règles

- Le groupe : les fiches non archivées rattachées à la campagne.
- Présents : `present_character_ids` si fourni, sinon la présence de la séance
  `session_ref` lue au hub, sinon tout le groupe. Les absents reçoivent l'XP et les
  jalons, sauf si la campagne les exclut (XP-6).
- Mode XP (XP-2, XP-5) : `source=encounter` (créatures vaincues, calcul du moteur)
  ou `source=manual` (`amount` total). La part est ajoutée à chaque bénéficiaire ;
  si l'XP atteint le seuil d'un niveau supérieur au niveau de la fiche, ce niveau
  devient `pending_level`.
- Mode jalons (XP-3, XP-4) : un jalon validé ajoute un niveau en attente à chaque
  bénéficiaire (plafonné au dernier niveau publié par le moteur). Le MJ humain
  valide directement ; le MJ IA propose (`proposed`) et le MJ humain décide, sauf
  si la campagne n'a pas de MJ humain (`gm_type=ai`), auquel cas le MJ IA valide.
- Une attribution dans un mode différent de celui de la campagne : 409
  `progression_mode`.
- Annulation (MJ humain) : l'XP est retirée et la montée en attente recalculée ;
  pour un jalon, le niveau en attente est retiré. L'entrée reste au journal.

- Une fiche jamais créditée part du seuil d'XP de son niveau (un niveau 3 a 900 XP) ; si le niveau
  dépasse l'XP (montée par jalon ou par le MJ), l'XP remonte au seuil de ce niveau.
- Une attribution d'XP n'efface pas un niveau en attente venu d'un jalon.
- Écritures sérialisées dans le processus (SQLite) : rejeu, proposition ouverte et XP sont relus dans la
  transaction qui écrit ; deux attributions simultanées sont toutes deux comptées.
- Seul le service `service/gm-agents` attribue au nom du MJ IA ; les autres services peuvent seulement lire.
  Un joueur voit le journal sans les identifiants du MJ ni la liste brute des présents.

## Écran web

`/campaigns/{campaign}/progression` (lien « Progression du groupe » sous la barre d'XP de la fiche) : mode,
XP et montée en attente de chacun, journal. Le MJ humain y valide ou rejette les propositions du MJ IA,
annule une attribution, attribue de l'XP (mode XP) ou valide un jalon (mode jalons).

## Rôles

| Action | Joueur | MJ humain | MJ IA (service) |
|---|---|---|---|
| Lire la progression et le journal | oui (sans les propositions) | oui | oui |
| Attribuer de l'XP | non (403) | oui | oui |
| Déclarer un jalon | non (403) | validé | proposé |
| Valider, rejeter, annuler | non | oui | non (403) |

## REST

- `GET /api/v1/campaigns/{campaign}/progression` (characters:read)
- `POST /api/v1/campaigns/{campaign}/xp-awards` (characters:state)
- `POST /api/v1/campaigns/{campaign}/milestones` (characters:state)
- `POST /api/v1/campaigns/{campaign}/awards/{award}/decision` (`validate` ou `reject`)
- `POST /api/v1/campaigns/{campaign}/awards/{award}/cancel`
- `GET /api/v1/characters/{id}/progression` : XP, seuil suivant, `can_level_up` et
  `notice` (« Tu peux monter de niveau » / « You can level up »), affiché sur la fiche.

`{campaign}` est l'identifiant de campagne sans le préfixe `campaign/`.
MCP : `get_campaign_progression`, `award_xp`, `award_milestone`, `decide_milestone`,
`cancel_award`, mêmes contrôles (le pont MCP appelle la REST).
