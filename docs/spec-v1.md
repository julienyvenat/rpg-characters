# Characters — contrat v1

Ticket 01. FastAPI, SQLModel, Python >=3.10, SQLite en développement/tests.
PostgreSQL et migrations validés avant déploiement. Service indépendant,
aucune lecture des bases rules/media/codex/hub ; appels REST ou MCP seulement.
[Conventions communes](../../docs/conventions-inter-services.md) et
[identité v1](../../docs/identity-v1.md) normatifs ; vérification d'identité
via la bibliothèque partagée [rpg-kit](../../rpg-kit/README.md) (roue vendue).

## Périmètre et sources

Possède fiches PJ, choix de création/progression, inventaire et état persistant
(PV, ressources, conditions). Rules possède textes/références et tables de
mécanique ; codex possède univers et objets/PNJ ; media possède portraits.
Table possède positions, dés, initiative et tours. Aucun champ position,
round ou initiative dans la fiche ; aucun session_id servant d'autorisation.

Sources AIGM examinées : routes main.py 124–210 et 401–480,
engine/services/character_service.py, engine/tools.py grant_loot/equip_item,
engine/game_systems/srd52.py, modèles Character et formulaires React.
Le vieux character_schema ne contrôle que les clés, pas les types/valeurs.
Le formulaire convertit librement des valeurs. HP/AC sont dupliqués entre
stats et colonnes, et une route crée un personnage par nom sans identité.
Ces comportements ne sont pas repris. Les résumés mécaniques dans les prompts
AIGM ne sont pas normatifs : rules SRD 5.2.1 et ses sources font foi.

V1 : adaptateur D&D SRD 5.2.1, PJ mono-classe niveaux 1–20, références de
classes/espèces/historiques/dons/équipement/sorts issus de l'édition épinglée.
Multiclasse, édition maison, import massif AIGM, calcul de combat, PNJ codex,
édition collaborative et règles générées par LLM hors v1. Les capacités
mécaniques non encore structurées bloquent les opérations correspondantes ;
aucune estimation présentée comme une règle validée.

## Modèle et invariants

IDs locaux character/<uuid>, inventory-slot/<uuid>, character-event/<uuid>.
Références interservices characters:character/<uuid>, rules:<type>/<slug>
avec edition_id, codex:universe/<uuid>, codex:item/<uuid>, media:asset/<uuid>.
Claims/campaign_ref local campaign/<uuid> selon identité ; références de
campagne interservices hub:campaign/<uuid> dans les messages interservices.

| Entité | Données |
|---|---|
| Character | id, owner_sub, campaign_ref nullable, universe_ref, edition_id, adapter_id/version, schema_version, mechanics_version/hash, name, description, description_public, lang, data JSON, derived JSON, state JSON, version, portrait_asset_ref nullable, created_at/updated_at UTC |
| InventorySlot | id, character_id FK, item_ref, edition_id, quantity entier positif, equipped, snapshot public attribué, version |
| CharacterEvent | id, character_id FK, sequence, operation_id UUID, actor_sub, type, changement validé, version résultante, date UTC |
| OperationReceipt | clé (actor_sub, character_id, operation_id), type d'opération, empreinte canonique, résultat ; transaction commune à la mutation |

name/description sont le texte du propriétaire, jamais un contenu SRD.
Libellés d'interface, erreurs descriptives et noms de catalogue en/fr.
Chaque référence rules garde édition, source, licence, attribution et avis
éventuel de modification. Les réponses de fiche/calcul/validation/export
conservent cette provenance sans compléter une licence inconnue par défaut.

`data` contient les choix et valeurs d'entrée du joueur, validés par un JSON
Schema propre à l'édition. `derived` contient uniquement les valeurs calculées
par l'adaptateur. `state` contient les ressources courantes, contrôlées contre
les maxima dérivés. Aucun HP/AC supplémentaire contradictoire dans data.
Le client ne peut écrire owner_sub, derived, versions, provenance mécanique
ou un état arbitraire par PATCH des choix. Séparation des DTO stricte.

Univers/édition immuables après création ; changer exige une nouvelle fiche
validée, pas un changement silencieux de système. Une fiche peut être privée
hors campagne ou appartenir à une campagne unique. Affectation/détachement :
propriétaire humain, appartenance actuelle et campagne/univers/édition
concordants vérifiés via hub/codex. Pas de réattribution du propriétaire.
Une fiche engagée dans une session ne change pas d'affectation.

JSON Schema versionné Draft 2020-12 détenu par characters ; validators locaux,
aucun `$ref` HTTP, chargement de fichier client ou exécution de code de schéma.
Schemas bornés et connus côté serveur ; le client fournit uniquement data.
Validation structurelle : types stricts (bool n'est pas entier), bornes,
champs supplémentaires refusés, listes sans doublons ; erreurs avec chemins
connus, sans contenu privé. Corps <=256 Kio, texte borné et profondeur limitée.
Validation sémantique ensuite : références de la bonne édition, choix permis
à ce niveau, compétences/équipement/sorts cohérents, options présentes dans
le catalogue de l'adaptateur. Référence absente/ambiguë : refus, jamais devinée.

## Adaptateurs et contrat rules

Interface SystemAdapter : schema(edition), validate_choices(data,catalog),
compute(data,inventory,catalog), validate_state(state,derived),
apply_level_change et apply_state_operation. Déterministe, sans LLM ni réseau
implicite. La façade obtient un catalogue autorisé puis transmet un snapshot
versionné. Un adaptateur factice permet de tester le core sans règles D&D.

Le premier adaptateur choisit une édition SRD 5.2.1 existante via list_editions,
jamais la première entrée d'un catalogue non contrôlé. Les choix référencent
les slugs existants ; défaut niveau 1. Les options de génération de valeurs
sont déclarées par l'adaptateur et validées ; aucun tirage arbitraire du client
présenté comme tirage serveur. Progression avec gain fixe validé du catalogue,
pas de multiclasse. Les calculs (modificateurs, maîtrise, maxima PV, CA,
vitesse, compétences/sauvegardes, ressources et emplacements) citent les
références de l'édition et des tables épinglées.

Rules sert déjà éditions/sections/entités/filtres/recherche, mais l'API n'a
pas encore un catalogue mécanique structuré et versionné pour characters.
Suivi rules12 requis : `GET /api/v1/editions/{edition}/character-mechanics` et
outil `get_character_mechanics(edition,lang)`. Réponse : édition, version/hash,
sources/attribution, capacités prises en charge, schémas de tables déclarés,
options et tables de progression par classe/niveau, ressources et propriétés
mécaniques équipement/sorts nécessaires. Données, pas expressions exécutables.
Aucune formule de prompt AIGM ni analyse de Markdown au runtime.

En attendant rules12 PASS, characters02 peut implémenter client/core/factice ;
characters03 (adaptateur D&D) doit tester le catalogue réel avant PASS.
Absence/indisponibilité : 503 ; capacité requise non prise en charge : 422,
aucun calcul partiel marqué valide. Cache d'un snapshot mécanique immuable
avec hash/source déjà validés ; création/progression ne changent jamais
silencieusement de snapshot. Les versions nouvelles nécessitent migration
explicite et validation avant adoption, historique conservé.

## Autorisation et concurrence

JWT RS256 typ at+jwt, issuer hub/JWKS configurés, audience rpg-characters.
Scopes characters:read, characters:write (choix), characters:state (jeu).
Dev issuer seulement double activation explicite ; stdio RPG_TOKEN_FILE
privé relu et vérifié à chaque outil. Aucun token ni credential en URL/log.

Propriétaire humain : lecture complète, modification de ses choix, opérations
sur son état. MJ humain : lecture complète et état de sa campagne, pas choix
si non propriétaire. Joueur : sa fiche complète et vue publique des autres
fiches dans la même campagne. Service : campagnes gm explicites et scopes
read/state ; aucune propriété humaine ni modification des choix. Admin global
sans appartenance : aucun accès supplémentaire aux fiches de campagne.
Hors campagne : propriétaire seulement ; aucune mutation machine.

Toute écriture vérifie compte/membership courants via hub avant mutation ;
indisponibilité/exclusion refusées même sur idempotence/cache hit. Permission
appliquée dans le repository avant sérialisation/count/pagination. 404 pour
fiche invisible. Portrait demandé par propriétaire : contrôle owner puis
job media avec identité de destination rpg-media validée côté serveur ;
aucun token rpg-characters retransmis à media. Référence finale seulement si
job terminé, asset autorisé et propriété du portrait vérifiée côté media
contre le propriétaire de la fiche (décision Julien 2026-10-19, media11).
La lisibilité d'un asset révélé ne prouve pas sa propriété ; aucune URL
fournie par le navigateur.

Toutes mutations demandent expected_version et operation_id UUID. Transaction
atomique : contrôle de version, validation/calcul, état/inventaire, événement
et receipt. Version périmée 409 ; même operation_id+payload restitue le résultat
sans double dépense ; payload différent 409. Checks d'autorisation répétés
avant replay. Repos/consommation jamais doublés par retry. Quantity positive,
pas d'inventaire négatif ; ressource dépensée seulement si disponible.
Équiper exige propriétaire/characters:write et validité mécanique ; grant_loot
exige MJ courant/characters:state, référence codex/rules contrôlée pour cette
campagne ; use_item exige état autorisé et effet connu de l'adaptateur.
Historique sans mutation ni suppression indépendante de sa fiche.

## Façades

Base REST /api/v1, OpenAPI /api/docs et /api/openapi.json, healthz JSON commun.
lang en/fr défaut en ; toutes listes items/total/limit/offset, 1..200 défaut50,
offset>=0, filtre autorisation avant total. Champs localisés typés en/fr.

| Route | Comportement |
|---|---|
| GET /systems et /systems/{edition}/schema | Schéma et capacités des adaptateurs déclarés, attribution ; characters:read |
| POST /characters | Propriétaire déduit du JWT humain, choix/univers/édition validés ; characters:write |
| GET /characters | Liste avec filtre univers/campagne ; lecture complète seulement propriétaire/MJ, sinon projection publique autorisée |
| GET /characters/{uuid} | Vue autorisée complète ou publique de campagne |
| PATCH /characters/{uuid}/choices | Propriétaire, expected_version/operation_id, recalcul |
| POST /characters/{uuid}/level-up | Propriétaire, choix de progression, recalcul versionné |
| POST /characters/{uuid}/state | Opération métier contrôlée : dégâts/soins/ressource/repos/conditions ; pas JSON libre |
| GET /characters/{uuid}/inventory et /history | Vue complète propriétaire/MJ, paginée ; joueurs tiers refusés |
| POST /characters/{uuid}/inventory/operations | grant/equip/use contrôlés par droits et adaptateur |
| POST /characters/{uuid}/portrait-jobs | Propriétaire, crée job media et référence privée autorisée |
| GET /characters/{uuid}/export | JSON versionné attribué, propriétaire/MJ seulement |

Projection publique explicitement construite : id, nom, description publique
séparée, portrait révélé, niveau/classe publics, nom d'espèce, aucune note,
inventaire, ressource courante, choix, owner_sub ou journal. Masquage aussi
pour recherche/réponses d'erreur/export. Suppression logique propriétaire,
refus pendant session active ; aucune suppression cascade interservice.
Erreurs communes 400/401/403/404/409/422/429/500/503 avec request_id UUID,
logs UTC JSON stderr sans valeurs privées. Réponses privées no-store.

MCP HTTP /mcp et stdio : list_systems, get_character_schema, create_character,
list_characters, get_character, update_choices, level_up, update_state,
grant_loot, equip_item, use_item, get_inventory, get_history, request_portrait.
Même core/DTO/autorisation que REST, descriptions de permissions et effets,
isError + enveloppe commune pour erreurs métier. Tests de concordance.

UI pages serveur/Jinja et htmx (choix technique v1) : liste, création guidée,
fiche, inventaire, progression, historique, portrait asynchrone ; 390 px,
FR/EN et formulaires avec validation serveur. Hub/table restent React.
SSO Authorization Code PKCE S256 : retours exacts enregistrés côté hub,
state lié à la session locale, échange serveur, tokens serveur uniquement.
Cookie opaque __Host-rpg-session Secure HttpOnly Lax Path=/ sans Domain ;
CSRF + Origin sur toutes mutations par cookie. Pas de JWT localStorage.
UI privée refusée tant que SSO hub n'est pas configuré ; tests fake explicites.

## Phases et vérification

01 spec ; 02 squelette/client rules/core et adaptateur factice ; 03 adaptateur
SRD après rules12 ; 04 création guidée ; 05 niveaux/historique ; 06 état de jeu ;
07 REST ; 08 MCP ; 09 UI ; 10 Docker ; 11 revue finale. Chaque ticket testé,
commité, review, PASS indépendant puis done avec Objectif actualisé.

Tests : types/bornes/options invalides, sources/édition/hash, calculs sur
fixtures réelles attribuées, PV/ressources/repos/inventaire, concurrence et
idempotence, joueur/MJ/propriétaire/machine/admin, fuite avant pagination,
cohérence REST/MCP/UI, CSRF/Origin/SSO, fichier privé stdio, logs sûrs.
Pas de PASS D&D sans données mécaniques réelles validées. Aucun remote/push,
compte réel, clé réelle ou déploiement NAS dans cette tâche.

Questions Julien : aucune pour cette spec ; choix techniques explicités.
Dépendances techniques : rules12 mécanique, hub04 membership et hub03 SSO,
codex pour vérification d'univers/objets. Clients factices uniquement en tests,
aucun bypass de validation/autorisation dans les façades de production.
