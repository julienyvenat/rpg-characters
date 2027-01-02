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
inventaire, historique, export JSON et association de portrait media. Le catalogue de création est explicitement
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

`PATCH /api/v1/characters/{uuid}/portrait` associe `media:asset/<uuid>` avec
`expected_version` et `operation_id`. Le propriétaire humain seul peut le faire.
Characters dérive propriétaire et campagne de la fiche, demande une attestation
REST au service media sous son jeton dédié, revérifie les droits et pose la
référence sous CAS avec reçu historique. Le rejeu exige une nouvelle attestation.
Voir [contrat portrait](character-portrait.md).

Les opérations d'état de campagne sont maintenant autorisées au propriétaire
membre courant, au MJ humain et au service MJ avec scope characters:state.
Le provider serveur revérifie compte/service actif et rôle de campagne live
concordant au claim, avant chaque appel core, y compris replay. Sources journal :
player, human_gm, agent ; aucun rôle global admin ne remplace le membership.
Initialisation, équipement et métadonnées exigent characters:write et restent
réservés au propriétaire humain membre courant. Aucun service/MJ tiers ne
modifie les choix ou les métadonnées d'un propriétaire.

## Configuration des dépendances

- `CHARACTERS_HUB_SECRET_FILE` (recommandé) : secret du client de service `characters` ;
  characters émet et renouvelle lui-même ses jetons par audience (hub, codex, media) et
  ignore alors les trois variables `*_TOKEN_FILE` ci-dessous (repli historique). Audiences,
  scopes et grants : [service-tokens.md](service-tokens.md).
- `CHARACTERS_HUB_ORIGIN` : origine fixe, HTTPS par défaut.
- `CHARACTERS_HUB_TOKEN_FILE` : token machine **audience rpg-hub**, scope
  `hub:membership` et `hub:read`. Hub doit autoriser `global_membership` pour la vérification
  du compte sans campagne et les campagnes pertinentes pour les lectures.
- `CHARACTERS_CODEX_ORIGIN` : origine fixe pour la vérification d'univers.
- `CHARACTERS_CODEX_TOKEN_FILE` : token d'audience **rpg-codex**, scope
  `codex:read`, autorisé à lire l'univers demandé.
- `CHARACTERS_MEDIA_ORIGIN` : origine fixe HTTPS du service media.
- `CHARACTERS_MEDIA_TOKEN_FILE` : jeton de service Hub **audience rpg-media**,
  `sub=service/characters`, scope `media:read`, global_membership pour les
  portraits privés et allocation gm pour les campagnes concernées.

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

Création en campagne et univers : livrés par la tâche 14 (a98a79d, 99046f2).

Progression en campagne : `level-up` est autorisé au seul propriétaire de la
fiche (source `player` revérifiée auprès du hub) ; MJ, service et joueur tiers
sont refusés. Repos : `POST /api/v1/characters/{id}/rest` (scope
`characters:state`) est réservé au MJ humain ou au service MJ ; le serveur
génère l'identifiant de repos, journalise la déclaration comme preuve et un
rejeu avec une déclaration différente donne 409. Une fiche privée refuse (403).
`GET /api/v1/characters/{id}/check-bonus?check=` calcule initiative,
`ability/<a>`, `save/<a>` et `skill/<compétence>` depuis le catalogue épinglé
(lecture complète requise) ; la table compétence→caractéristique est la table SRD
épinglée par sha256 (identique à rpg-rules `/check-rules`), et les effets de
conditions non modélisés sont signalés. `GET .../check-bonuses` renvoie tous les
checks d'un coup. Propositions du MJ, informations d'histoire et jets de d20 :
voir [flux de table](character-table-flow.md).

Thème de l'univers (CDC Direction artistique par univers, lot 6) : `GET /api/v1/characters/{id}/theme` (mêmes droits
que la fiche) renvoie `{"theme": {"accent", "accent_strong", "accent_soft", "on_accent", "title_font"}}` ou
`{"theme": null}`. Il est lu au codex (`GET …/art-direction/theme`, compte `service/characters`, scope `codex:read`,
sans grant) et gardé 5 minutes ; sans univers, sans fiche ou codex injoignable, c'est `null`, donc la charte. Les écrans
d'un personnage rattaché à un univers lient `/characters/{id}/theme.css`, qui pose ces valeurs sur les variables de la
charte (`--da-gold…`, `--da-font-title`). La CSP interdit le style en ligne, d'où cette feuille à part, vide pour la
charte. Les polices de titres sont servies par l'application (`web/static/title-fonts.css`).

Moteur de règles (lot 9) : `GET /api/v1/characters/{id}/rules-context` renvoie l'extrait de fiche envoyé
à rpg-rules, et `POST .../rules-effects` applique les briques `resource.spend`, `item.consume` (après
confirmation du joueur) et les dégâts ou soins résolus. Voir [contexte de règles](rules-context.md).

Sur une fiche de campagne, le propriétaire ne peut que monter de niveau :
rollback et changement de choix sont refusés (422, décision : seule la
progression lui est réservée). Les checks `ability/*` et `save/*` sont
indisponibles (`unsupported_feat_effects`) si la fiche porte un don dont
l'effet n'est pas modélisé (ex. Résilient).

Repos : `initial_hp` est une déclaration du MJ, non prouvée par le serveur.
Un MJ humain qui possède la fiche est classé « player » et ne peut donc pas
déclarer de repos sur sa propre fiche.

Détachement, archivage et restauration : voir la section suivante (livrés, hub 11 consommé).
Les opérations de capacité et d'inventaire de campagne sont décrites
ci-dessous.

## Détachement de campagne et archivage (tâche 07)

`POST /api/v1/characters/{uuid}/campaign/detach` et
`DELETE /api/v1/characters/{uuid}` (corps JSON obligatoire, comme les autres
mutations : `{"expected_version": n, "operation_id": "<uuid>"}`, champs
supplémentaires refusés en 422). Outils MCP équivalents :
`detach_character_campaign` et `archive_character` (même corps, mêmes reçus) ;
la restauration est décrite plus bas.
Scope `characters:write`, **propriétaire humain seulement** : MJ, service,
joueur tiers et admin global reçoivent 403/404 ; un MJ qui possède la fiche est
classé « player » (comme pour le repos). Les identités sont revérifiées en direct
(compte actif, membership concordant au claim) à chaque appel, rejeu compris.

Gardes Hub, évaluées avant toute écriture et refaites au rejeu (fail closed) :

1. engagement : `GET hub /api/v1/campaigns/{uuid}/character-engagement?character_ref=characters:character/<uuid>`
   (jeton service `hub:read`, alloué gm ; réponse exacte
   `{campaign_ref, character_ref, engaged:bool}`, toute autre forme est refusée).
   `engaged=true` (participant actif d'une session `open`/`running`, verrou qui
   survit à l'expiration de présence) donne **409** ;
2. affectation : le roster `GET hub /campaigns/{uuid}/members` (paginé, borné,
   cohérence totale/doublons vérifiée) ne doit plus référencer la fiche comme
   `character_ref` d'un membre, sinon **409** (le membre doit d'abord choisir
   une autre fiche : sinon Hub garderait une référence orpheline).

Hub injoignable, réponse invalide, jeton absent ou refusé : **503**, sans aucun
changement. Fiche inconnue, non possédée ou campagne révoquée : 404. Version
périmée, `operation_id` rejoué avec un autre contenu, fiche non attachée : 409.
Un rejeu identique renvoie le reçu d'origine après nouvelle vérification des
droits et de Hub.

Détachement : refusé (409) si la fiche porte des objets/capacités Codex ou des
objets marqués (`instance_id`), qui appartiennent à la campagne. Il remet
`campaign_ref`, `universe_ref` et `portrait_asset` à `null` (comme l'attache pose
déjà le portrait à `null`), incrémente la version, ajoute la révision
`detach_campaign` (avec `previous_campaign_ref`) et un reçu. La fiche redevient
privée. Elle ne peut être ré-associée qu'à la **même** campagne que celle de
son historique de détachement (409 sinon), via `PATCH .../campaign`.

Archivage (suppression douce) : refusé (409) si la fiche porte des actifs qui
empêcheraient son détachement ultérieur : objets/capacités Codex ou objets
marqués (`instance_id`). Les retirer, transférer ou confisquer selon les droits
applicables avant d'archiver. Pose `archived_at`, révision
`archive` et reçu `{id, archived: true, version}` ; le journal et les transferts
restent rejouables (un don de quête déjà exécuté se rejoue après archivage du
donneur). Une fiche archivée est introuvable (404) pour tous les lecteurs
(propriétaire, MJ, joueurs, public), absente des listes, de l'export, de
l'historique et refuse toute écriture ou transfert, sauf la restauration
ci-dessous. L'archivage est **réversible** par son propriétaire. Colonne
`archived_at` ajoutée automatiquement aux bases SQLite existantes.

### Restauration d'une fiche archivée

`POST /api/v1/characters/{uuid}/restore` (outil MCP `restore_character`), corps
`{"expected_version": n, "operation_id": "<uuid>"}` (version = celle de la fiche
archivée, 422 si champ en trop). Mêmes contrôles serveur que l'archivage :
`characters:write`, **propriétaire humain courant uniquement**, compte revérifié
en direct. Service : 403 ; MJ non propriétaire, admin global, autre joueur :
404 identique à un identifiant inconnu (aucune fuite d'existence : la fiche
archivée reste introuvable pour tous, propriétaire compris, sur toute autre
route). Effet : `archived_at` remis à `null`, `version` + 1, révision `restore`
(visible dans `/history` avec `restored: true`, après `archive`) et reçu ; la
réponse est la fiche privée complète du propriétaire. Fiche non archivée,
version périmée, `operation_id` rejoué avec un autre contenu ou déjà utilisé
par une autre opération : 409. Rejeu identique : même reçu (les droits et, pour
une fiche de campagne, Hub sont revérifiés avant de le servir). Cycle
archive -> restore -> archive possible indéfiniment.

Fiche de campagne : l'archivage ne détache pas, la fiche archivée reste donc
rattachée à sa campagne (`campaign_ref`, `universe_ref` conservés ; elle ne
peut de toute façon être ré-associée qu'à cette seule campagne). La
restauration revalide fail closed, avant toute écriture :

1. le claim de campagne du jeton doit correspondre au rôle Hub courant (le
   propriétaire est toujours membre) ;
2. la campagne existe encore côté Hub, avec la même édition, et l'univers Codex
   de la fiche est toujours celui de la campagne (même lecture que l'attache) ;
3. la fiche n'est ni engagée dans une session, ni affectée à un membre Hub
   (mêmes gardes que l'archivage).

Sinon **409** (membre exclu/rôle changé, campagne ou univers différent, fiche
engagée ou affectée) ; **503** si Hub/Codex sont injoignables ou répondent de
façon inexploitable. La fiche reste archivée et aucune révision n'est écrite :
jamais de fiche restaurée référençant une campagne dont son propriétaire est
exclu. Les enveloppes d'erreur étant volontairement génériques, le motif n'est
pas dans le corps : il se déduit du contexte (cette section et la description
de l'outil MCP). Même fenêtre TOCTOU Hub que ci-dessous.

#### Impasse résolue : restauration avec détachement d'office (opt-in)

Avant, une fiche archivée gardait son `campaign_ref` : si la campagne avait
disparu, si l'édition/l'univers ne correspondaient plus ou si le propriétaire
en avait été exclu, `restore` était refusé (409) et `detach` impossible sur une
fiche archivée. L'archivage n'était pas réversible. Corps de `restore`
(champ optionnel, `false` par défaut, booléen strict, REST et MCP) :

```json
{"expected_version": 2, "operation_id": "<uuid>", "detach_if_campaign_invalid": true}
```

Le détachement n'est **jamais implicite** : sans cette option, rien ne change
(409). Avec elle, et **seulement sur une preuve explicite** du Hub/Codex, la
fiche est restaurée *détachée* dans la même transaction :

- preuve acceptée : le Hub répond que le propriétaire n'est plus membre
  (`identity/check` : `active: false`, motif `owner_not_member`) ; ou la
  campagne est absente (propriétaire non membre **et** réponse HTTP 404 explicite
  du Hub sur les ressources de la campagne, motif `campaign_absent`, le contrôle
  d'identité ayant prouvé que le service y est alloué) ; ou le Hub/Codex ont lu
  la campagne, **avec des corps bien formés**, et son édition ou son univers
  diffèrent de ceux de la fiche (motif `campaign_incompatible`) ;
- **aucune panne n'est une preuve** : Hub/Codex injoignables, 401/403/5xx,
  réponse ambiguë ou mal formée (corps Hub sans `id`/`universe_ref`/`edition_id`
  texte, ou `id` d'une autre campagne ; corps Codex sans `id` identique ou sans
  `edition_id` texte), jeton invalide, ou 404 alors que le propriétaire est
  toujours membre : **503** fail closed, même avec l'option, état inchangé. Le
  claim de jeton périmé alors que le Hub dit « membre » reste un 409 simple ;
- garde-fous conservés, option ou non : **409** si la fiche est engagée dans une
  session ou affectée à un membre dans le Hub ; **409** si elle porte des
  objets/capacités Codex ou des objets marqués (`instance_id`), même règle que
  `detach_campaign`, qu'elle ne contourne pas ;
- seul le propriétaire humain peut l'utiliser (service 403, MJ/admin/autre
  joueur 404, comme pour toute restauration).

Effet, comme `detach_campaign` : `campaign_ref`, `universe_ref` et
`portrait_asset` à `null`, `archived_at` à `null`, **une seule** version + 1, une
seule révision `restore` et un reçu haché. La réponse est la fiche complète plus
`detached: true`, `previous_campaign_ref`, `previous_universe_ref` et
`detach_reason` ; ces champs figurent aussi dans le reçu haché et dans
`/history` (entrée `restore` avec `restored: true`, `detached: true`,
`previous_campaign_ref`). Rejeu avec le même `operation_id` et le même corps :
même reçu, sans revérifier la campagne (la fiche est privée) ; avec une option
ou un contenu différent : 409. Avec l'option, une campagne valide est restaurée
normalement (rattachée) : l'option ne détache jamais une fiche utilisable. Sans
option, le hachage du reçu est celui d'avant l'ajout du champ.

Ensuite la fiche est une fiche privée ordinaire. Une fiche n'étant associée
qu'à **une** campagne, elle ne peut être ré-associée (`PATCH .../campaign`)
qu'à la même campagne (le détachement d'office compte dans l'historique, 409
pour une autre), et seulement si celle-ci redevient valide (le propriétaire y
est réinvité, l'édition/univers corrects).

Conduite à tenir quand `restore` renvoie 409 sans qu'on sache pourquoi : (1)
si le Hub confirme que le propriétaire est encore membre mais que son jeton a
un claim de campagne périmé, obtenir un nouveau jeton et réessayer ; (2)
réessayer plus tard si la fiche est engagée/affectée ; (3) si la campagne est
inutilisable pour de bon, relancer avec `detach_if_campaign_invalid: true` ;
(4) si cela renvoie encore 409, la fiche porte des objets/capacités Codex ou
des objets marqués : ils appartiennent à la campagne et une fiche archivée est
en lecture seule, donc seule voie : se faire réintégrer dans la campagne
(réinvitation), restaurer normalement, retirer ces objets/capacités (MJ), puis
détacher normalement. Depuis la garde d'archivage, une nouvelle archive ne peut
plus entrer dans cette impasse. Les archives créées avant cette garde peuvent
encore porter ces actifs ; si leur campagne a définitivement disparu, elles
restent archivées et nécessitent une intervention opérateur contrôlée sur le
journal et le registre des instances. Une simple modification de la fiche en
base casserait le rejeu ou dupliquerait une instance. Ce détachement ne
contourne pas la politique « une campagne par
fiche ». Les erreurs étant génériques, un 409 ne dit pas laquelle des causes
s'applique.

Lister ses fiches archivées : `GET /api/v1/characters?archived=only` (défaut
`archived=exclude`) ; MCP `list_characters` avec `archived: "only"`. Réservé au
propriétaire humain authentifié : n'expose que **ses** fiches archivées (filtre
SQL sur le propriétaire, compte revérifié, aucune vérification de campagne pour
qu'il puisse choisir), service 403, aucun autre rôle n'en voit une seule. Même
pagination et filtres `campaign_ref`/`universe_ref` ; chaque entrée est un
résumé (`id`, `name`, `level`, `class_ref`, `species_ref`, `description_public`,
`campaign_ref`, `universe_ref`, `version`, `archived: true`, `archived_at`), pas
la fiche complète. La liste normale, son total, l'export, la présence, les dons
et transferts et les lectures d'autres services ignorent toujours les fiches
archivées.

### Migration de la colonne `archived_at` (déploiement)

Au démarrage, `optional_character_archive` ajoute `archived_at` (nullable, sans
défaut) aux tables `character` existantes, car `create_all` ne modifie jamais une
table déjà créée. **Aujourd'hui characters tourne sur SQLite (volume
`characters_data`, moteur codé en dur dans `api/characters.py`)** : la branche
SQLite (`ALTER TABLE character ADD COLUMN archived_at DATETIME`) est celle qui
s'applique en production, au premier démarrage du nouveau conteneur, sans action
opérateur. Le service n'a pas encore de chemin PostgreSQL (la base `characters`
est provisionnée mais inutilisée, cf. `docs/deployment.md` de la plateforme) ;
une branche PostgreSQL est néanmoins prête pour la migration SQLite -> Postgres.

Branche PostgreSQL (`ALTER TABLE character ADD COLUMN IF NOT EXISTS archived_at
TIMESTAMP WITH TIME ZONE`, type déduit du modèle, `lock_timeout` 10 s,
idempotente, métadonnées seules) : le rôle applicatif doit être propriétaire de
la table (il l'a créée via `create_all`) ; sinon exécuter en opérateur :

    psql -h <hôte> -U rpg_admin -d characters -c 'ALTER TABLE character ADD COLUMN IF NOT EXISTS archived_at TIMESTAMP WITH TIME ZONE;'

Vérification : `psql -d characters -c '\d character'` doit lister `archived_at |
timestamp with time zone`, et `SELECT count(*) FROM character WHERE archived_at IS
NOT NULL;` doit renvoyer 0 avant tout archivage.

Rollback : redéployer l'image précédente est sans danger (la colonne nullable
supplémentaire est ignorée par l'ancien code ; SQLModel n'y lit que ses colonnes).
Le retrait n'est nécessaire que pour purger : seulement si aucune fiche n'a été
archivée (`SELECT count(*) ... archived_at IS NOT NULL` = 0), puis
`ALTER TABLE character DROP COLUMN IF EXISTS archived_at;` (SQLite >= 3.35 :
même commande sans `IF EXISTS`). Sinon, conserver la colonne : la supprimer
ressusciterait les fiches archivées.

Non vérifié contre un vrai serveur PostgreSQL (aucun disponible dans
l'environnement de développement, pas de pilote installé) : le SQL généré et
l'idempotence sont testés par `tests/test_archive_detach07.py`, pas son exécution.

### Limite connue : fenêtre TOCTOU avec les sessions Hub

La garde « fiche non engagée » est une lecture Hub (`character-engagement`)
faite **avant** l'UPDATE local, sans verrou côté Hub : une session peut s'ouvrir
(participant actif) pendant l'appel (quelques ms, jusqu'au délai HTTP de 5 s) et
la fiche serait quand même détachée ou archivée. Atténuations : la garde est
rappelée juste avant l'écriture (après lecture de la fiche, du reçu et de la
version), et l'UPDATE est une compare-and-swap sur `version` (et `archived_at IS
NULL`) qui échoue en 409 si la fiche a bougé localement entre-temps. Cette CAS ne
protège pas contre un engagement côté Hub. Conséquence si la fenêtre est perdue :
la session voit une fiche détachée/archivée (404/403 aux lectures suivantes) ;
le propriétaire peut ensuite restaurer une fiche archivée via `/restore`.
Fermer complètement la fenêtre exige un verrou ou une réservation côté Hub
(hors périmètre de cette tâche, Hub inchangé).

## Dons, objets marqués et capacités (tâche 16)

`POST /characters/{id}/inventory/grants` permet au MJ (`characters:grant`,
membership campagne frais) d'octroyer ou confisquer un item. `quest` et `bound`
portent un `instance_id` UUID et une quantité 1 ; le registre des instances
empêche qu'un même objet soit présent sur deux fiches. Les objets Codex
`codex:item/<slug>` sont lus sous le grant service de l'univers en campagne,
puis un instantané typé est épinglé dans le journal pour le replay hors réseau.
Un item `rules:equipment` de Codex utilise la mécanique du catalogue épinglé ;
un item homebrew reste descriptif. Le client ne peut pas ajouter/retirer un
objet via l'ancienne opération d'état en campagne.

`POST /characters/{id}/inventory/transfers` transfère immédiatement du
propriétaire à une autre fiche de la même campagne (`kind=gift`) avec les deux
versions attendues et un UUID idempotent ; les deux révisions, événements et le
registre d'instance sont commités ensemble. Le MJ peut forcer (`kind=force`)
ou, pour un MJ humain seulement, annuler un transfert antérieur
(`kind=reverse`, `reverses_operation_id`),
avec motif et lien au reçu initial. Un `quest` exige d'abord
`POST /characters/{id}/inventory/quest-gift-approvals` par un MJ humain sur le
don exact ; un `bound` exige un transfert forcé. Les retries recontrôlent Hub.

`POST /characters/{id}/abilities/operations` gère `grant_ability`,
`use_ability`, `remove_ability` et `restore_ability`. Les capacités rules sont
les `rules:feat/*` et `rules:spell/*` présents dans le catalogue épinglé ; les
`codex:ability/*` sont lus dans l'univers/campagne de la fiche. Leur usage est
un compteur de charges, sans exécution d'effet ; les repos rechargent selon
l'instantané, et un retrait/ré-octroi conserve la dette. L'octroi, le retrait
et la restauration exigent un MJ (`characters:grant`), distinct du propriétaire.
Un retrait exige d'abord `POST /characters/{id}/abilities/removal-approvals`
par le propriétaire actif ou tous les joueurs actifs du roster Hub ; le service
MJ ne peut jamais voter. Le roster est relu, paginé, au moment du retrait.
Le token `CHARACTERS_HUB_TOKEN_FILE` doit donc avoir `hub:read` et une
allocation GM courante dans la campagne ; sans cela le retrait échoue fermé.
L'approbation MJ d'un don `quest` doit encore être courante au moment du commit ;
une fois le don commité, son reçu garde cette preuve historique et reste
idempotent si le donneur possède toujours ses droits courants.
La provenance d'un objet est dans les événements, audits et reçus liés aux
versions, plutôt que dans deux champs du slot : une pile libre peut réunir des
unités issues de plusieurs octrois ou dons, et un seul `granted_by`/`transfer_id`
sur cette pile serait ambigu. Les instances marquées restent identifiées par
leur UUID unique et leur chaîne de transferts auditée.

Validation : `.venv/bin/python -m pytest -q`. Intégration hub réel quand le
dépôt frère rpg-hub est présent et les dépendances de l'extra `[integration]`
sont installées. Fixtures SRD attribuées réelles, signatures RSA, projection,
revocation/exclusion/retry, concurrence optimiste, CSRF/Origin, bornes/erreurs.

## Génération et lecture privées de portrait pour l'UI

`POST /api/v1/characters/{uuid}/portrait-jobs` accepte un prompt borné du
propriétaire humain sous `characters:write` et retourne le job Media (202). Un personnage
rattaché à un univers transmet son `universe_ref` : media applique la fiche de style de
l'univers (direction artistique, lot 5, DAU-6). Propositions d'un nouveau portrait au style
de l'univers : voir [flux de table](character-table-flow.md).
`GET /api/v1/characters/{uuid}/portrait-jobs/{job_uuid}` suit le job pour ce
propriétaire. `GET /api/v1/characters/{uuid}/portrait-image` sert l'image déjà
associée sous `characters:read`, au propriétaire seulement, avec no-store et
nosniff. Les autres lecteurs de la fiche ne reçoivent pas le fichier privé.

Characters déduit l'identité propriétaire et la campagne de la fiche avec
autorisation Hub fraîche avant et après l'appel Media. Son jeton `aud=rpg-media`
doit porter `media:generate` et `media:read` ; Media revalide le propriétaire,
la campagne et l'identité service. Le job est créé au nom du joueur, uniquement
avec un modèle approuvé et gratuit au prix garanti nul. Aucun modèle gratuit :
aucun job, et l'association d'un portrait existant reste disponible.

## Portrait révélé en campagne

La projection publique de `GET /api/v1/characters` et
`GET /api/v1/characters/{uuid}` inclut `portrait_asset` et
`portrait_revealed: true` seulement si Media atteste la révélation de l'asset
pour ce lecteur humain, membre actuel de la campagne. Une image non révélée
reste absente de la projection. Cette preuve de lisibilité ne sert jamais à
associer un portrait : l'association exige toujours la preuve de propriété.

`GET /api/v1/characters/{uuid}/revealed-portrait-image` sert PNG/JPEG aux
membres actuels si l'asset est toujours révélé, avec no-store et nosniff.
Characters revérifie fiche et appartenance après l'appel ; Media vérifie à
nouveau droits Hub du lecteur et du service, campagne, type et révélation.
Un retrait de visibilité coupe immédiatement la lecture suivante.
Les listes vérifient les portraits de la page par un seul appel Media borné à
200 entrées. Si Media est indisponible, la fiche et la liste restent lisibles
sans portrait révélé ; la route d'image refuse alors la lecture.

Lorsqu'une fiche privée rejoint une campagne, son association à un portrait
Media privé est retirée atomiquement avec le rattachement : un asset sans
campagne ne peut pas être lu sous la nouvelle campagne. Le propriétaire peut
ensuite associer un portrait de campagne dont Media confirme la propriété.

## Export PDF de la fiche (CDC Exports PDF, lot 0)

`GET /api/v1/characters/{uuid}/pdf?lang=fr|en&ink=normal|light` (scope read, JWT ou cookie SSO) renvoie
`application/pdf` en `Content-Disposition: attachment` (`<nom>-fiche.pdf`, `<nom>-fiche-encre-legere.pdf` en anglais
`-sheet` / `-light-ink`), `Cache-Control: no-store`, `nosniff`. Mêmes droits que l'export JSON : propriétaire, MJ
humain de la campagne ou service MJ ; un autre joueur de la campagne reçoit 403, un inconnu 404 ; `ink` inconnu : 422.
Le portrait n'est intégré que comme sur la fiche : le sien pour le propriétaire, celui que Media révèle pour le MJ
humain, aucun pour un service ; Media indisponible donne une fiche sans portrait, jamais une erreur. Le PDF est
construit en mémoire et rien n'est écrit sur le serveur. Décision technique, gabarits et style :
[`pdf-export.md`](pdf-export.md).

`GET /api/v1/characters/{uuid}/notebook/pdf?lang=fr|en&ink=normal|light` : le carnet entier du joueur propriétaire en PDF (403 pour tout autre appelant), voir [`pdf-export.md`](pdf-export.md).
