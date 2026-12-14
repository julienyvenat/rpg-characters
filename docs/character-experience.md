# XP et montée de niveau (lots 0 à 3)

CDC « XP et montée de niveau » v1.0 (validé le 02/12/2026), exigences XP-2 à XP-8.
Le lot 2 (assistant de montée de niveau, XP-8 à XP-10) est décrit plus bas.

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
| Annuler une montée de niveau (lot 3) | non (403) | oui | non (403) |
| Demander une suggestion (lot 3) | son personnage | non | non |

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

## Assistant de montée de niveau (lot 2)

Le joueur propriétaire monte son personnage pas à pas : points de vie, sous-classe (au niveau de classe 3),
aptitudes, don ou amélioration de caractéristique, sorts, puis récapitulatif. Chaque étape affiche ce
qu'apporte le niveau. **Aucune règle n'est codée ici** : ce qu'apporte le niveau, les choix disponibles et
leur vérification viennent de rpg-rules (`POST /api/v1/editions/{edition}/level-up/options` et
`/level-up/check`, catalogue épinglé de la fiche). La montée validée passe ensuite par la montée existante,
revalidée localement, en une seule transaction.

- En campagne, l'assistant n'ouvre que si une montée est en attente (`can_level_up`), sinon 409
  `no_pending_level`. Hors campagne, il est toujours ouvert (une classe ; le multiclassage reste dans le
  formulaire manuel `/characters/{id}/level-up`).
- Points de vie selon le réglage de la campagne (`hit_points`) : `average` (valeur fixe) ou `roll`. Le dé
  de vie est lancé par ce service au premier passage sur l'étape et gardé dans le brouillon : revenir ou
  reprendre ne relance pas. La demande de transition garde `{"method": "roll", "roll": n}` ; la montée
  directe (`POST …/level-up`, MCP `level_up`) refuse un lancer fourni par le client (422). Hors campagne : moyenne.
- Reprise (XP-8) : les choix sont gardés dans `levelupdraft` (un brouillon par fiche, lié au niveau de
  départ). Le joueur peut s'arrêter et reprendre plus tard ; la fiche n'est modifiée qu'à la validation.
  Revenir sur une étape efface les choix des étapes suivantes, qui peuvent en dépendre. Un brouillon dont
  la fiche a changé de niveau est abandonné.
- Validation : vérification complète par le moteur, puis `level_up` atomique avec l'`operation_id` du
  brouillon (rejouable). Une panne pendant l'écriture laisse la fiche intacte et le brouillon en place.

REST (joueur propriétaire, `characters:write`) :

- `GET /api/v1/characters/{id}/level-up/assistant` : étape en cours, étapes, `gains`, champs de l'étape,
  choix faits, PV (`method`, `roll`, `gain`, `die`), `operation_id`.
- `POST …/level-up/assistant/step` `{"step": "features", "values": {"weapon_mastery": […]}}` : 422
  `level_up_refused` avec le détail par champ (`field`, `code`, `message` FR/EN) si le moteur refuse.
- `POST …/level-up/assistant/back` `{"step": "hit_points"}` ; `POST …/level-up/assistant/apply`
  `{"operation_id": …}`.

Écran : `/characters/{id}/level-up/assistant` (une étape par page, sans JavaScript, FR + EN) ; la notice
« Tu peux monter de niveau » de la fiche y mène.

Tests : `tests/test_level_up_assistant.py` (faux moteur = copie de `rpg_rules/core/level_up.py`, vérifiée
identique quand rpg-rules est voisin) et `tests/test_level_up_rules_real.py` (vrai moteur en processus,
ignoré sans rpg-rules voisin).

## Suggestions de l'IA et annulation par le MJ (lot 3)

XP-11 et XP-12 du CDC.

**Suggestion (XP-11).** Sur une étape à choix de l'assistant (sous-classe, aptitudes, don, sorts), le joueur
propriétaire peut demander une suggestion, avec une question facultative (« quel sort choisir pour un
soigneur ? »). Ce service envoie à rpg-gm-agents (`POST /api/v1/level-up-suggestions`, jeton de service
`gm-agents:run`) l'étape, ses champs et **les choix valides publiés par le moteur** (`level-up/options`), avec
leurs libellés. Il ne garde de la réponse que les choix encore dans ces listes (forme et nombre compris), puis
les fait revérifier par le moteur (`level-up/check`) : un champ refusé est retiré, et l'explication de l'IA est
alors remplacée par un texte neutre (elle pourrait conseiller le choix écarté). Rien n'est enregistré :
l'écran affiche l'explication et présélectionne les choix, le joueur valide en continuant.

- `POST /api/v1/characters/{id}/level-up/assistant/suggestion` `{"question": "…"}` (≤ 500 caractères,
  propriétaire, `characters:write`) → `{step, explanation, picks: [{field, value, labels}]}`. 409
  `no_choice_to_suggest` sur les étapes points de vie et récapitulatif ; 503 si rpg-gm-agents ne répond pas.
- MCP : `suggest_level_up`.

**Annulation par le MJ (XP-12).** Le MJ humain de la campagne annule la **dernière** montée de niveau d'une
fiche, si la fiche n'a pas changé de niveau ni de choix depuis et si la montée a été faite dans cette campagne
(pas avant un rattachement ; sinon 409 `level_up_not_cancellable`). La fiche
revient aux données de la révision d'avant la montée, revalidées par l'adaptateur ; l'état de table (PV courants,
ressources dépensées, inventaire) est gardé et réconcilié comme lors d'une montée. Le niveau annulé redevient en attente
(`pending_level` au moins égal à ce niveau, même si une attribution d'XP l'avait effacé) et le joueur refait la
montée avec l'assistant ; rejouer l'ancienne validation répond 409 `level_up_cancelled`. Si les PV de la campagne sont
lancés, le dé de vie de la montée annulée est repris : annuler ne sert pas à relancer un mauvais jet.

Journal : une révision `level_up_cancel` au nom du MJ (`restored_version` = révision rétablie) et sa trace
`levelupcancellation` (raison, `request_id`, révision annulée, dé de vie) ; `/history` montre `reason` et
`cancelled_version`. Écran : « Annuler la dernière montée » (avec raison) sur la page de progression du groupe, pour
le MJ humain. Le rejeu du journal vérifie la trace,
que la révision annulée est une montée et que la fiche rétablie est identique à celle d'avant.

- `POST /api/v1/characters/{id}/level-up/cancel` `{"expected_version", "operation_id", "reason"}` (MJ humain,
  `characters:state`) ; rejouable par `operation_id`. Un joueur et le MJ IA reçoivent 403.
- MCP : `cancel_level_up`.

Tests : `tests/test_level_up_suggestion.py`, `tests/test_level_up_cancel.py`.
