# API personnages — ticket 07

API REST `/api/v1`, OpenAPI `/api/openapi.json`, documentation `/api/docs`.
JWT hub/JWKS d'audience `rpg-characters` ; scopes read/write/state selon
l'opération. Cookies SSO opaques existants : les mutations exigent Origin
égal à l'origine UI et `X-CSRF-Token` fourni par `/auth/me`.

Routes livrées : systems/schema/creation-options/ability-rolls ; création,
liste filtrée par univers/campagne, fiche, remplacement des choix au niveau 1
avant initialisation de l'état, level-up, rollback, opérations d'état, equip,
inventaire, historique, export JSON. Le catalogue de création est explicitement
épinglé à la version progression revue ; les mutations d'une fiche reprennent
sa version de catalogue enregistrée. Aucun upgrade implicite.

Création et jets : `expected_version: 0` et `operation_id` UUID canonique.
Autres mutations : version actuelle positive et operation_id UUID.
Création/jets ont un receipt atomique avec les enregistrements métier ;
mutation/receipt/journal partagent la transaction pour les autres opérations.
Une mutation répétée vérifie les droits courants avant de restituer son receipt.
Corps limités à 256 Kio, profondeur JSON 32, DTO de choix stricts ; bool n'est
pas accepté comme entier. Erreurs FR/EN communes, aucun input privé exposé.

Le repository limite les candidats par identité/campagne puis applique
l'autorisation avant total et pagination. Fiches privées : propriétaire humain.
Campagne : membership live hub et claim concordants ; propriétaire/MJ humain
et service MJ : vue complète, autre joueur : projection publique explicite.
Sans appartenance, admin global ne reçoit aucun privilège supplémentaire.
Historique/inventaire/export refusés aux joueurs tiers.

## Configuration des dépendances

- `CHARACTERS_HUB_ORIGIN` : origine fixe, HTTPS par défaut.
- `CHARACTERS_HUB_TOKEN_FILE` : token machine **audience rpg-hub**, scope
  `hub:membership`. Hub doit autoriser `global_membership` pour la vérification
  du compte sans campagne et les campagnes pertinentes pour les lectures.
- `CHARACTERS_CODEX_ORIGIN` : origine fixe pour la vérification d'univers.
- `CHARACTERS_CODEX_TOKEN_FILE` : token d'audience **rpg-codex**, scope
  `codex:read`, autorisé à lire l'univers demandé.

Les fichiers sont relus pour chaque appel ; fichier régulier appartenant au
processus, permissions privées, sans symlink, taille <=16 Kio. Aucun token
characters n'est transféré à hub/codex. Timeout borné, pas de redirection ou
proxy d'environnement ; réponse structurée bornée. Aucun cache membership.
`GET hub /api/v1/identity/check` suit le contrat actuel : campaign_ref vide
pour le compte hors campagne. Dépendance absente/indisponible : 503 ; compte
inactif : 403 ; fiche de campagne devenue invisible : 404.

## Limites et dépendances restantes

Codex ne fournit actuellement aucun endpoint REST `/api/v1/universes/{id}`
ni outil MCP get_universe (inspection des sources locales). Le client de
vérification respecte le contrat utilisé par hub Dependencies.universe mais
la création HTTP en production reste refusée 503 tant que codex ne livre pas
ce contrat. Tests uniquement : gateway/univers explicites factices ; le hub
et JWKS sont réels dans l'intégration de workspace.

Les mutations de campagne restent refusées par le core privé (422) ; les
lectures autorisées sont disponibles. L'affectation/détachement, suppression
logique avec vérification d'une session active, descriptions/portrait et
jobs media ne sont pas encore exposés. L'ajout/retrait arbitraire d'objet via
la façade est refusé ; grant/use nécessitent contrats codex et effet mécanique
contrôlé. Les opérations d'état prises en charge suivent les capacités de
la version épinglée. Ces limitations empêchent un PASS du ticket complet.

Validation : `.venv/bin/python -m pytest -q`. Intégration hub réel quand le
dépôt frère rpg-hub est présent et les dépendances de l'extra `[integration]`
sont installées. Fixtures SRD attribuées réelles, signatures RSA, projection,
revocation/exclusion/retry, concurrence optimiste, CSRF/Origin, bornes/erreurs.
