# API personnages — ticket 07

API REST `/api/v1`, OpenAPI `/api/openapi.json`, documentation `/api/docs`.
JWT hub/JWKS d'audience `rpg-characters` ; scopes read/write/state selon
l'opération. Cookies SSO opaques existants : les mutations exigent Origin
égal à l'origine UI et `X-CSRF-Token` fourni par `/auth/me`.
Le cookie SSO n'est consulté que si la requête n'a **aucun** en-tête
`Authorization` : un en-tête présent mais vide ou mal formé donne 401, sans
repli sur le cookie (comme codex).

Routes livrées : systems/schema/creation-options/ability-rolls ; création,
liste filtrée par univers/campagne, fiche, modification des métadonnées, remplacement des choix au niveau 1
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

`PATCH /api/v1/characters/{uuid}` : propriétaire humain, scope write,
expected_version positive, operation_id UUID et au moins un champ name
(1..200 caractères), description (<=16000) ou description_public (<=8000).
Null, propriétaire, campagne, portrait et tout champ supplémentaire refusés.
CAS, révision mécanique inchangée et receipt du résultat historique partagent
la transaction ; replay ne restaure pas les anciens compteurs/métadonnées.

Les opérations d'état de campagne sont maintenant autorisées au propriétaire
membre courant, au MJ humain et au service MJ avec scope characters:state.
Le provider serveur revérifie compte/service actif et rôle de campagne live
concordant au claim, avant chaque appel core, y compris replay. Sources journal :
player, human_gm, agent ; aucun rôle global admin ne remplace le membership.
Initialisation, équipement et métadonnées exigent characters:write et restent
réservés au propriétaire humain membre courant. Aucun service/MJ tiers ne
modifie les choix ou les métadonnées d'un propriétaire.

## Configuration des dépendances

- `CHARACTERS_HUB_ORIGIN` : origine fixe, HTTPS par défaut.
- `CHARACTERS_HUB_TOKEN_FILE` : token machine **audience rpg-hub**, scope
  `hub:membership`. Hub doit autoriser `global_membership` pour la vérification
  du compte sans campagne et les campagnes pertinentes pour les lectures.
- `CHARACTERS_CODEX_ORIGIN` : origine fixe pour la vérification d'univers.
- `CHARACTERS_CODEX_TOKEN_FILE` : token d'audience **rpg-codex**, scope
  `codex:read`, autorisé à lire l'univers demandé.

Les fichiers sont relus pour chaque appel par `rpg_kit.secrets.read_token_file` :
fichier régulier (ni lien symbolique ni FIFO, ouverture non bloquante) appartenant
à l'UID du processus, mode 600 ou 400, taille <=16 Kio, jeton ASCII sans espace
interne ; dossier contenant non lien symbolique, appartenant à cet UID ou à root,
sans écriture groupe/autres ; chemins avec composant `.`, `..` ou vide refusés. Aucun token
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

Les changements de choix/progression/rollback en campagne restent refusés
par leur core privé (422) ; les lectures et compteurs autorisés sont disponibles. L'affectation/détachement, suppression
logique avec vérification d'une session active, portrait et jobs media ne sont pas encore exposés. L'ajout/retrait arbitraire d'objet via
la façade est refusé ; grant/use nécessitent contrats codex et effet mécanique
contrôlé. Les opérations d'état prises en charge suivent les capacités de
la version épinglée. Ces limitations empêchent un PASS du ticket complet.

Validation : `.venv/bin/python -m pytest -q`. Intégration hub réel quand le
dépôt frère rpg-hub est présent et les dépendances de l'extra `[integration]`
sont installées. Fixtures SRD attribuées réelles, signatures RSA, projection,
revocation/exclusion/retry, concurrence optimiste, CSRF/Origin, bornes/erreurs.
