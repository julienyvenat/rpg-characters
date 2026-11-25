# Création et rattachement à une campagne

Une création HTTP peut être privée, sans campagne ni univers, ou liée à une
campagne. `POST /api/v1/characters` conserve ses champs de création et ajoute
`campaign_ref` optionnel, canonique `campaign/<uuid>`. `universe_ref` devient
optionnel/nullable. Hors campagne, un univers renseigné est refusé422. En
campagne, l'univers est dérivé de la campagne hub ; un univers explicitement
fourni doit correspondre exactement. L'édition doit également correspondre.
Le propriétaire provient exclusivement de l'identité humaine authentifiée.

Exemple de création en campagne (les choix complets proviennent du schéma) :

```json
{
  "name": "Elarion",
  "expected_version": 0,
  "operation_id": "81578bde-1ce8-4218-8ec5-49364a31e3fa",
  "campaign_ref": "campaign/fd9b1bdc-f17c-46c9-a342-bdd9329b9c0d",
  "edition_id": "dnd5e-srd-5.2.1",
  "choices": {}
}
```

`choices:{}` n'est pas une création valide ; il représente ici le bloc complet
retourné par le guide. La réponse complète201 contient `owner_sub`,
`campaign_ref`, `universe_ref`, `edition_id`, `version`, les données validées,
le catalogue épinglé et le snapshot privé `combat` existant. Un retry identique
renvoie le reçu de création, après vérification des droits courants.

Une fiche privée existante peut être rattachée par son propriétaire :

```http
PATCH /api/v1/characters/<uuid>/campaign
Content-Type: application/json

{"campaign_ref":"campaign/fd9b1bdc-f17c-46c9-a342-bdd9329b9c0d","expected_version":1,"operation_id":"81578bde-1ce8-4218-8ec5-49364a31e3fa"}
```

MCP `set_character_campaign(ident=<uuid>, body=<même corps>, lang="fr")` appelle
exactement cette route. Le corps est strict : propriétaire, univers, édition,
rôle et valeurs dérivées ne sont pas des entrées acceptées. La fiche doit être
sans campagne. Son univers est complété depuis la campagne si absent ; un
univers historique existant doit être compatible et n'est jamais remplacé.
Aucun détachement ou transfert n'est exposé. Une fiche déjà rattachée répond409,
sauf retry de l'opération initiale identique. Une version périmée, réutilisation
d'opération avec un contenu différent ou collision d'opération répond409.

Le changement de référence et l'incrément de version, la révision `campaign`
et son reçu sont atomiques. Le reçu contient les références, l'acteur et le
résultat vérifié par hash ; il survit au redémarrage. L'historique HTTP/MCP
expose la campagne, l'univers et l'ancien univers de la révision de rattachement.
Les données de choix/progression, état, catalogue et leurs hashes restent
identiques. La projection combat est recalculée avec la nouvelle version de
fiche. Après les lectures de catalogue et le replay, la campagne cible et son grant
codex sont relus avant le CAS ou la restitution du reçu. L’appartenance humaine
est vérifiée en dernier, après ces appels distants. La création réitère également
ce contrôle après le calcul des choix et avant insertion/reçu.
Les permissions courantes sont vérifiées avant tout retry ; une exclusion
ou un grant retiré ne permet pas de récupérer un ancien reçu par cette mutation.

## Autorité et credentials serveur

Le compte humain exige `characters:write`, un compte actif, une appartenance
hub courante `player` ou `gm` correspondant à son JWT et à la campagne cible.
Le statut global admin ne remplace pas l'appartenance. Un MJ ou service ne peut
pas rattacher la fiche d'un autre propriétaire.

Le client machine **characters** possède deux credentials distincts :

- audience `rpg-hub`, scopes `hub:membership` et `hub:read`, allocation `gm`
  aux campagnes autorisées ; `global_membership:true` pour le contrôle de compte
  hors campagne ; fichier privé `CHARACTERS_HUB_TOKEN_FILE` ;
- audience `rpg-codex`, scope `codex:read`, allocation `gm` aux mêmes campagnes ;
  fichier privé `CHARACTERS_CODEX_TOKEN_FILE`.

Les tokens proviennent du vrai hub, restent côté serveur, fichiers réguliers
mode600 appartenant à l'utilisateur du processus. Ils sont relus à chaque appel
pour permettre leur rotation ; le provisionneur doit les renouveler avant leur
expiration de cinq minutes. Aucun JWT utilisateur n'est propagé à une autre
audience. Les destinations sont les origins fixes de configuration, sans
redirection ni proxy ambiant ; les réponses sont bornées et vérifiées.

Le propriétaire de l'univers codex doit avoir lié cet univers à la campagne et
accorder à `service/characters` un `UniverseServiceGrant` pour cette campagne,
avec `operations:["read"]`. Routes existantes :
`POST /api/v1/universes/{slug}/campaigns` et
`POST /api/v1/universes/{slug}/service-grants`. Characters lit ensuite
`GET /api/v1/universes/{slug}?campaign_ref=campaign/<uuid>` avec sa propre
identité machine. Un grant manquant ou une dépendance indisponible échoue avant
la transaction, sans fiche partielle ni rattachement perdu. Les erreurs amont
restent normalisées, sans credentials ou exception brute.

## Ordre du parcours hub/table

1. Le joueur rejoint la campagne par invitation hub.
2. Il crée sa fiche avec `campaign_ref`, ou rattache sa fiche privée par PATCH.
3. Il assigne sa référence par
   `PUT /api/v1/campaigns/{uuid}/character`, corps
   `{"character_ref":"characters:character/<uuid>"}`.
4. Le MJ planifie puis ouvre/démarre la session hub ; le joueur signale sa
   présence via `PUT /api/v1/sessions/{uuid}/presence` avec cette même référence.
5. Table lit le contexte hub, vérifie la présence/appartenance et dereférence
   la fiche via son identité service propre.

Characters ne demande pas une assignation hub préalable à l'étape2 : le hub
exige déjà le rattachement de la fiche lors de l'étape3. Cette séparation évite
la dépendance circulaire. Hub13 (`ec6e776`) corrige également son lecteur de
références : le champ métier `data` d'une fiche n'est pas une enveloppe HTTP à
déballer ; l'identité de fiche doit rester à la racine.

L'ancien champ univers SQLite non-nullable est migré transactionnellement en
nullable lors de l'ouverture : lignes, références, contraintes, index et triggers
sont conservés. La migration est idempotente, une structure de colonnes inconnue
est refusée. Les fiches historiques avec univers restent lisibles/rattachables
sans modification automatique de leur univers.

Le formulaire de création permet une campagne optionnelle et un univers
optionnel ; sans ces deux champs il produit une fiche privée. Ce delta ne clôt
ni le ticket07 général, ni08, ni les parcours UI complets, ni le contrat de
transfert ; le détachement et l'archivage sous contrôle de la fiche engagée en
session, ainsi que la restauration d'une fiche archivée (revalidation de la
campagne, jamais de fiche restaurée vers une campagne dont le propriétaire est
exclu), sont décrits dans `characters-rest.md`.

Impasse de la restauration résolue : une fiche archivée garde son `campaign_ref`
et ne peut être détachée tant qu'elle est archivée ; si la campagne disparaît,
devient incohérente (édition/univers) ou si le propriétaire en est exclu,
`restore` était donc refusé sans issue. `restore` accepte maintenant l'option
explicite `detach_if_campaign_invalid` (propriétaire seul, défaut `false`) :
sur preuve **explicite** du Hub/Codex (propriétaire non membre, campagne absente
= 404 après contrôle d'identité réussi, édition/univers différents dans des
réponses bien formées) la fiche est
restaurée détachée dans la même transaction (`campaign_ref`, `universe_ref`,
`portrait_asset` à `null`, comme `detach_campaign`), avec `detached: true` et
l'ancienne campagne dans la réponse, le reçu et l'historique. Une panne ou une
réponse ambiguë ou mal formée (corps sans les champs attendus, `id` différent)
reste un 503 (jamais un détachement), une fiche engagée/affectée ou portant des
objets/capacités Codex ou marqués reste un 409 (règle de `detach_campaign`
inchangée). La fiche détachée reste soumise à « une seule campagne » : elle ne
se ré-associe qu'à la même, si elle redevient valide. Contrat Hub exploité :
`identity/check` répond `active: false` pour un non-membre (200) mais 403 si le
service n'est pas alloué ; les lectures de campagne répondent 404 pour une
campagne absente ou non allouée, d'où la règle « 404 = absence seulement après
un contrôle d'identité réussi ».

Limite connue (TOCTOU) : la garde « fiche non engagée » interroge le Hub avant
l'écriture locale, sans verrou côté Hub ; une session ouverte pendant l'appel
(quelques ms à 5 s) n'est pas détectée. Atténuation : garde rappelée juste avant
l'UPDATE et compare-and-swap sur la version locale (qui ne couvre pas l'état Hub).
Détails et conséquences dans `characters-rest.md`.

## Preuves

`tests/test_campaigns.py` couvre politique stricte, tiers et admin nonmembre,
provenance des credentials sortants, version/retry/concurrence, historique,
redémarrage, état et progression préexistants, univers historique compatible et
migration avec ligne/révision/index existants.

`tests/test_campaigns_real.py` lance de vrais hub/rules/codex/characters HTTP,
avec leurs clés, tokens, catalogue et grants. Invitations, univers, campagnes,
création/rattachement, assignation, transitions, présence et lecture sont de
vraies routes. Aucun `campaign_ref`, vitesse ou initiative n'est injecté en SQL.
Le test appelle les vrais `IdentityVerifier`, `Hub.authorize` et
`Sources.character` de table sur ces services. Il contrôle aussi deux campagnes,
un tiers, un retrait réel de grant codex et une exclusion hub. Les comptes et
clés d'émission constituent uniquement le provisionnement initial de test.
