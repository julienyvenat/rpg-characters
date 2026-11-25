# Revue indépendante et état de livraison — 2026-10-14

> Archive historique. La revue finale actuelle est `docs/review-11-final.md` (PASS, 2026-10-21) ; les tâches 07 et 08 ont leur verdict dans `docs/review-07-08-final.md`.

Le code livré des tickets 07, 08 et 09 reçoit un **PASS limité** aux fonctions
ci-dessous. L'objectif complet reste **bloqué** : ces tickets sont incomplets.
Docker et l'extension du formulaire de profil ont reçu les revues complémentaires
ci-dessous. Aucun déploiement n'est validé par ce rapport.

## API 07 — `d3f4d99`

Le fournisseur d'autorisation du core vérifie auprès du hub le compte/service
actif et le rôle de campagne actuel concordant au JWT, avant chaque opération
et replay. Propriétaire, MJ humain et service MJ produisent respectivement les
sources `player`, `human_gm` et `agent`. Le rôle global admin et un joueur tiers
ne donnent pas de droit supplémentaire. Équipement et métadonnées restent
réservés au propriétaire humain avec le scope requis.

Le PATCH du profil accepte seulement nom et descriptions bornés, contrôle la
version par CAS et persiste son reçu et sa révision dans la même transaction.
Un replay restitue le résultat historique sans rétablir les anciens compteurs.
DTO invalides, modifications concurrentes et révocations ont été vérifiés.

**PASS du delta livré.** Restent notamment le contrat univers codex réel,
l'affectation/détachement, la suppression avec contrôle de session, le portrait
media, grant/use et la progression de campagne. Ticket 07 non terminé.

## UI 09 — `59411d1`

Les pages métier utilisent la session opaque et délèguent leurs opérations à
REST. Aucun JWT n'est envoyé aux pages ou au stockage navigateur. Origin exact,
CSRF, contrôles de scopes, échappement Jinja, bornes des corps et erreurs sans
données privées sont présents. Templates et scripts sont locaux ; htmx désactive
eval et scripts de réponse, avec une CSP sans unsafe-inline/unsafe-eval.

Liste, fiche, inventaire, historique, création disponible et progression du
guerrier ont été vérifiés en FR/EN. Chromium réel valide 390 px, impression avec
attribution, navigation htmx, deux utilisateurs, absence d'erreur console et de
requête externe. Hub réel valide PKCE/JWKS jusqu'à la session UI, création avec
univers explicitement factice dans le test, logout et exclusion interutilisateur.

**PASS du périmètre initial livré.** L'assistant avancé, la progression des autres
classes, les portraits et les commandes de repos/ressources/campagne manquent.
La création de production dépend encore du contrat univers codex. La possibilité
de modifier l'état de campagne dans REST n'implique pas la présence de ces
commandes à l'écran.

### Extension de profil — `fd7bcee`

**PASS limité du delta.** Le propriétaire humain peut modifier son nom et ses
descriptions privée/publique, y compris en campagne. Le formulaire utilise le
PATCH déjà revu de 07 : mêmes DTO, contrôles de version, reçus, scopes et
autorisations hub fraîches. Origin et CSRF sont contrôlés avant délégation ;
champs inconnus ou répétés et textes hors bornes sont refusés. Jinja échappe les
valeurs des inputs/textareas et la projection publique masque la description
privée. Un MJ tiers et un joueur tiers ne peuvent modifier ce profil.

Tests indépendants sur l'archive du commit : **7 PASS**, dont les deux tests
Chromium réels et les contrôles metadata CAS/replay de l'API. Aucun nouveau
finding certain. Les fonctions avancées et dépendances décrites plus haut
restent absentes ; ticket 09 non terminé.

## MCP 08 — `a2cb089`

**PASS du delta de consignes/documentation.** Les instructions correspondent aux
droits de campagne désormais raccordés par 07. Le bridge conserve les contrôles
REST, les reçus et les refus sûrs. `check_bonus` et les fonctions dépendant des
contrats externes restent indisponibles. Une preuve joueur/agent n'est jamais
convertie en preuve serveur de repos.

## Vérifications indépendantes

Revues sur copies isolées obtenues par `git archive`, excluant les changements
Docker et UI en cours dans l'arbre partagé :

- Tests API mutations, UI HTTP et Chromium : **22 PASS**, un module hub ignoré
  dans l'archive sans dépôt frère.
- Relance avec `PYTHONPATH=/home/julieny/rpg-platform/rpg-hub` des intégrations
  membership et UI SSO : **2 PASS**, hub/JWKS réels.
- Tests MCP serveur et client après `a2cb089` : **11 PASS**.
- Construction de la wheel de `59411d1` en isolation : **PASS** ; archive
  contrôlée, **10 templates et 4 assets**, dont htmx et sa licence, présents.

Aucun nouveau finding fonctionnel ou de sécurité certain n'a été identifié dans
ces deltas. Ces tests ne constituent pas un PASS de la définition de fini.

## Docker 10 — `c5d4aba`

**PASS indépendant, ticket 10 terminé.** Reviewer `/root`, auteur
`/root/coder_rules_state` : Dockerfile, Compose, configuration, exclusions,
script et documentation relus après commit. Build reviewer réussi, image
`sha256:89675d23ba418ca2302d11206dd2e51d70aa63a8f2817d7c3d89af8e5fb530b5`.

Le reviewer a relancé `scripts/docker-smoke.py` avec son tag
`rpg-characters:task10-review` : publication loopback, santé, UID/GID 10001,
volume 0700, SQLite 0600, racine en lecture seule, templates/assets, refus
REST/MCP sans identité, persistance au redémarrage et HEALTHCHECK healthy.
Conteneur, volume et réseau temporaires nettoyés. L'accès au daemon est
désormais disponible via le groupe Docker existant (`sg docker`).

La suite complète après les derniers changements donne **186 tests PASS en
172,95 s**, Chromium et intégrations hub inclus. Ces preuves valident le
packaging et le lancement local ; les fonctions métier restantes et
l'intégration HTTPS de production conservent leur propre périmètre.

## Audit 11 contre l'objectif

| Point de la définition de fini | État vérifié |
| --- | --- |
| Création SRD complète via l'assistant | Core revu ; écran avancé incomplet et création réelle bloquée par codex |
| Valeurs dérivées et règles épinglées | Core 03–06 revu, catalogue/version/hash explicites |
| Niveaux 1–20 et état, dont repos, via REST/MCP | Core disponible ; progression de campagne et fournisseur de preuves de repos non raccordés aux façades |
| Identité et UI à 390 px | Droits livrés testés avec hub réel ; UI initiale testée, fonctions métier restantes explicites |
| Docker et revue finale | Docker local terminé avec build/runtime et revue indépendants PASS ; prérequis 07–09 incomplets |

Ticket 11 **blocked**, Objectif maintenu en cours. Les tâches 07–09 ne doivent
pas passer en done sur la base de leurs PASS partiels. La clôture exige les
contrats externes manquants, les fonctions locales restantes et leurs preuves
de revue. Aucun push ou déploiement n'a été effectué par le reviewer.
